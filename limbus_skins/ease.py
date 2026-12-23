"""Eased movement for a character drawn in still poses.

A pose sheet has no in-betweens, and baking them costs atlas room (sharpness) for a step that is
still a step. Limbus moves its own drawn frames with curves on the clip instead: position (binding
attribute 1), euler (4, customType 4) and scale (3) of [SpRenderer], beside the frame track. This
puts the same three on a repainted body's clips, timed off its own frame track, so every pose change
stays on the instant it was on: the idle breathes, a blow draws back, snaps forward and settles, a
guard braces, a dodge and a hit give way and come back. A sprite's pivot is its feet, so the feet
stay where the game stands them.

A streamed clip lists its curves in the order of its bindings: the continuous ones, the discrete
ones (the frame track), then the dense and the constant ones.
"""
import math
import re
import struct
import zlib

from .frames import INF, NEG, clip_kind
from .repaint import main_clips, prefab_objects

NODE = "[Transform,Fixed]ScaleAndPositionPivot/[Transform]PivotForAnim/[SpRenderer]"
PATH = zlib.crc32(NODE.encode())
TRANSFORM, POSITION, ROTATION, SCALE, EULER = 4, 1, 2, 3, 4
WIDTH = {POSITION: 3, ROTATION: 4, SCALE: 3, EULER: 3}      # curves a transform binding holds
STILL = {"gud": 0.34, "miss": 0.34, "dmg": 0.3, "dead": 0.7, "move": 0.5}   # seconds, for a motion drawn as a still
BREATHS = 2.4
REST = (0.0, 1.0, 1.0, 0.0)          # lean (degrees, + forward), scale x, scale y, step (heights, + forward)


# ---------------------------------------------------------------- the movement

def _breath(length):
    out = []
    n = 16
    for i in range(n + 1):
        ph = 2 * math.pi * i / n
        s = math.sin(ph)
        out.append((length * i / n, (0.5 * (math.sin(ph + 0.7) - math.sin(0.7)), 1 - 0.005 * s, 1 + 0.014 * s, 0.0)))
    return out


def _run(length):
    out = []
    n = 16
    for i in range(n + 1):
        s = math.sin(4 * math.pi * i / n)
        out.append((length * i / n, (6 + 0.8 * s, 0.985 - 0.004 * s, 1.015 + 0.008 * s, 0.0)))
    return out


def _still(kind, length):
    k = min(1.0, length / STILL[kind])
    path = {"gud": ((0.0, REST), (0.07, (-4.0, 1.035, 0.955, -0.02)), (0.17, (-1.5, 1.012, 0.985, -0.006)), (0.3, (-2.0, 1.018, 0.976, -0.01))),
            "miss": ((0.0, REST), (0.08, (-9.0, 0.985, 1.01, -0.06)), (0.3, (-4.0, 1.0, 1.0, -0.03))),
            "dmg": ((0.0, REST), (0.05, (-7.0, 1.02, 0.985, -0.045)), (0.16, (-2.0, 1.0, 1.005, -0.015)), (0.28, (-3.0, 1.0, 1.0, -0.02))),
            "dead": ((0.0, REST), (0.12, (-7.0, 1.0, 1.0, -0.02)), (0.3, (-10.0, 1.0, 0.985, -0.03)), (0.66, (-18.0, 1.01, 0.95, -0.05)))}[kind]
    return [(t * k, v) for t, v in path]


def _swing(beats, length):
    """beats: [(when, settles)] - the instants a pose arrives; the first may come after a wind-up."""
    drawn_back, thrown = (-5.0, 1.028, 0.965, -0.025), (4.0, 0.982, 1.024, 0.035)
    out = [(0.0, REST)]
    if beats[0] <= 0.02:                                  # no wind-up drawn: it comes in already swinging
        out = [(0.0, (-3.0, 1.015, 0.98, -0.02))]
        beats = [0.0] + list(beats[1:])
    ends = list(beats[1:]) + [length]
    for i, (t, end) in enumerate(zip(beats, ends)):
        gap = end - t
        last = i == len(beats) - 1
        if t > 0:                                         # drawn back up to the instant of the blow
            before = t - out[-1][0]
            if i == 0:
                out.append((out[-1][0] + 0.75 * before, drawn_back))
            elif before > 0.08:
                out.append((out[-1][0] + 0.7 * before, (-2.0, 1.012, 0.986, 0.008)))
        side = 1 if i % 2 == 0 else 0.6                   # a flurry's blows don't all lean alike
        hit = min(0.07, 0.4 * gap)
        out.append((t + hit, (thrown[0] * side, thrown[1], thrown[2], thrown[3])))
        rest = min(0.2, 0.65 * gap)
        if rest > hit + 0.02:
            out.append((t + rest, (1.4 * side, 1.005, 0.996, 0.024)))
        if last and gap > 0.45:
            out.append((t + min(gap, max(0.45, 0.8 * gap)), REST))
    clean = [out[0]]
    for t, v in out[1:]:
        if t - clean[-1][0] > 1 / 120:
            clean.append((t, v))
    return clean


def movement(kind, track, length):
    """[(time, (lean, scale x, scale y, step))] for a clip of `kind` whose frame track shows
    [(time, name of the drawing)] over `length` seconds; None for one left as it is."""
    if kind == "idle":
        return _breath(length)
    if kind == "move":
        return _run(length)
    if kind in STILL:
        return _still(kind, length)
    if not (kind.startswith("S") and kind[1:].isdigit()):
        return None
    beats, shown = [], None
    windup = len(track) > 1 and next((n for _, n in track if n != track[0][1]), None) == track[0][1] + "|smear"
    for t, name in track:
        pose = name.split("|")[0]                          # "Slash|smear": the drawing it is of
        fresh = pose != shown or (name.endswith("|smear") and beats and t - beats[-1] > 0.05)
        shown = pose
        if fresh and not (windup and t == track[0][0]):   # the first pose held back before its own smear: a wind-up
            if not beats or t - beats[-1] > 0.05:
                beats.append(max(0.0, t))
    return _swing(beats or [0.0], length)


# ---------------------------------------------------------------- the curves

def drawn_through(names):
    """Is a motion drawn frame by frame already (Lobotomy Corporation's own clips: one name, numbered)?"""
    stems = [re.sub(r"\d+$", "", n) for n in names]
    return len(names) > 3 and sum(stems.count(x) > 2 for x in stems) >= 0.7 * len(names)


def _tangents(ts, vs, loop):
    """Slopes that never overshoot a key (Fritsch-Carlson), the ends level or, on a loop, matched."""
    n = len(ts)
    d = [(vs[i + 1] - vs[i]) / (ts[i + 1] - ts[i]) for i in range(n - 1)]
    m = [0.0] * n

    def mean(a, b):
        return 0.0 if a * b <= 0 else 2 * a * b / (a + b)
    for i in range(1, n - 1):
        m[i] = mean(d[i - 1], d[i])
    if loop:
        m[0] = m[-1] = mean(d[-1], d[0])
    return m


def cubics(keys, loop=False):
    """[(time, (c3, c2, c1, c0))] of one curve through [(time, value)]: v(s) = ((c3 s + c2) s + c1) s + c0."""
    ts, vs = [t for t, _ in keys], [v for _, v in keys]
    if len(keys) == 1:
        return [(ts[0], (0.0, 0.0, 0.0, vs[0]))]
    m = _tangents(ts, vs, loop)
    out = []
    for i in range(len(ts) - 1):
        h, a, b = ts[i + 1] - ts[i], vs[i], vs[i + 1]
        out.append((ts[i], ((2 * (a - b) + h * (m[i] + m[i + 1])) / h ** 3,
                            (3 * (b - a) - h * (2 * m[i] + m[i + 1])) / h ** 2, m[i], a)))
    out.append((ts[-1], (0.0, 0.0, 0.0, vs[-1])))
    return out


def _word(f):
    return struct.unpack("<I", struct.pack("<f", f))[0]


def read_track(words):
    """[(time, [(curve, (c3, c2, c1, c0))])] of a streamed clip's words, the closing key left out."""
    raw = struct.pack(f"<{len(words)}I", *words)
    out, i = [], 0
    while i < len(words):
        t = struct.unpack_from("<f", raw, 4 * i)[0]
        n = words[i + 1]
        i += 2
        if math.isinf(t):
            break
        keys = []
        for _ in range(n):
            keys.append((words[i], struct.unpack_from("<4f", raw, 4 * (i + 1))))
            i += 5
        out.append((t, keys))
    return out


def write_track(track):
    words = []
    for t, keys in track:
        words += [NEG if t < -1e30 else _word(t), len(keys)]
        for c, co in sorted(keys):
            words += [c] + [_word(x) for x in co]
    return words + [INF, 0]


def value_at(track, curve, t):
    """What a curve reads at time t."""
    at, co = None, None
    for tm, keys in track:
        if at is not None and tm > t:
            break
        for c, k in keys:
            if c == curve:
                at, co = tm, k
    if co is None:
        return None
    s = 0.0 if at < -1e30 else t - at
    return ((co[0] * s + co[1]) * s + co[2]) * s + co[3]


def bindings(clip):
    """[(binding, its first curve, how many)] in curve order."""
    out, at = [], 0
    for b in clip["m_ClipBindingConstant"]["genericBindings"]:
        n = WIDTH.get(b["attribute"], 1) if b["typeID"] == TRANSFORM else 1
        out.append((b, at, n))
        at += n
    return out


def _binding(like, attribute):
    return dict(like, path=PATH, attribute=attribute, typeID=TRANSFORM, customType=4 if attribute == EULER else 0,
                script={"m_FileID": 0, "m_PathID": 0}, isPPtrCurve=0)


def add_curves(clip, more, loop):
    """Put the curves more = [(attribute, [three key lists])] on a clip's tree, after the continuous
    streamed ones it has. False (nothing changed) when its curves aren't laid out as expected."""
    data = clip["m_MuscleClip"]["m_Clip"]["data"]
    sc, delta = data["m_StreamedClip"], clip["m_MuscleClip"]["m_ValueArrayDelta"]
    have = bindings(clip)
    at = sc["curveCount"]
    total = at + sc.get("discreteCurveCount", 0) + data["m_DenseClip"]["m_CurveCount"] + len(data["m_ConstantClip"]["data"])
    slot = next((i for i, (_, first, _) in enumerate(have) if first == at), None)
    if slot is None or sum(n for *_, n in have) != total or len(delta) != total:
        return False
    n = 3 * len(more)
    track = {}
    for t, keys in read_track(sc["data"]):
        track[t] = [(c + n if c >= at else c, co) for c, co in keys]
    start = min(track) if track else NEG_TIME
    fresh, c = [], at
    for _, axes in more:
        for keys in axes:
            curve = cubics(keys, loop)
            track.setdefault(start, []).append((c, (0.0, 0.0, 0.0, keys[0][1])))
            for t, co in curve:
                track.setdefault(struct.unpack("<f", struct.pack("<f", t))[0], []).append((c, co))
            fresh.append({"m_Start": float(keys[0][1]), "m_Stop": float(keys[-1][1])})
            c += 1
    old = len(sc["data"])
    sc["data"] = write_track(sorted(track.items()))
    sc["curveCount"] = at + n
    clip["m_MuscleClip"]["m_ValueArrayDelta"] = delta[:at] + fresh + delta[at:]
    gb = clip["m_ClipBindingConstant"]["genericBindings"]
    like = have[0][0]
    clip["m_ClipBindingConstant"]["genericBindings"] = gb[:slot] + [_binding(like, a) for a, _ in more] + gb[slot:]
    clip["m_MuscleClipSize"] += 4 * (len(sc["data"]) - old) + 8 * n
    return True


def take_constants(clip):
    """Lift the constant transforms the donor pins [SpRenderer] with off the clip: {attribute: [values]};
    None when it moves it with curves of its own."""
    data, out = clip["m_MuscleClip"]["m_Clip"]["data"], {}
    first_const = data["m_StreamedClip"]["curveCount"] + data["m_StreamedClip"].get("discreteCurveCount", 0) + data["m_DenseClip"]["m_CurveCount"]
    mine = [(b, at, n) for b, at, n in bindings(clip) if b["typeID"] == TRANSFORM and b["path"] == PATH]
    if any(at < first_const for _, at, _ in mine):
        return None
    for b, at, n in reversed(mine):
        vals = data["m_ConstantClip"]["data"]
        out[b["attribute"]] = list(vals[at - first_const:at - first_const + n])
        del vals[at - first_const:at - first_const + n]
        del clip["m_MuscleClip"]["m_ValueArrayDelta"][at:at + n]
        clip["m_ClipBindingConstant"]["genericBindings"].remove(b)
        clip["m_MuscleClipSize"] -= 12 * n
    return out


NEG_TIME = struct.unpack("<f", struct.pack("<I", NEG))[0]


def _node(env, ids):
    """([SpRenderer]'s transform tree, the sign of the x scale it stands under), or None."""
    from .repaint import _hierarchy
    trs, names = _hierarchy(env, ids)
    for i, n in names.items():
        if n != "[SpRenderer]":
            continue
        chain, j, sign = [], i, 1
        while j in trs:
            chain.append(names[j])
            if j != i and trs[j]["m_LocalScale"]["x"] < 0:
                sign = -sign
            j = trs[j]["m_Father"]["m_PathID"]
        if "/".join(reversed(chain[:-1])) == NODE:
            return trs[i], sign
    return None


def frame_track(clip):
    """[(time, index into pptrCurveMapping)] of [SpRenderer]'s frames, or None."""
    for b, first, _ in bindings(clip):
        if b.get("isPPtrCurve") and b["path"] == PATH:
            return [(max(0.0, t), int(co[3])) for t, keys in read_track(clip["m_MuscleClip"]["m_Clip"]["data"]["m_StreamedClip"]["data"])
                    for c, co in keys if c == first]
    return None


def apply(env, target, drawn, height, foreign=frozenset(), extra=(), skip=(), idle_time=None):
    """Ease body `target`'s clips, in place. drawn: {sprite id: name of the drawing it now shows};
    height: how tall the character stands, in units; skip: kinds already drawn frame by frame.
    Returns notes."""
    ids, roots = prefab_objects(env, target, forms=True)
    node = _node(env, ids)
    if node is None:
        return ["eased: no, its frames hang on another node"]
    base, sign = node
    q = base["m_LocalRotation"]
    if abs(q["x"]) + abs(q["y"]) + abs(q["z"]) > 1e-4:
        return ["eased: no, its frames stand turned"]
    objs = {o.path_id: o for o in env.objects}
    clips = set(extra)
    for r in roots:
        clips |= set(main_clips(env, r) or ())
    done, left = [], []
    for cid in sorted(clips):
        o = objs.get(cid)
        if o is None or cid in foreign:
            continue
        t = o.read_typetree()
        frames = frame_track(t)
        if not frames:
            continue
        mapping = [p["m_PathID"] if p["m_FileID"] == 0 else 0 for p in t["m_ClipBindingConstant"]["pptrCurveMapping"]]
        shown = [(tm, mapping[k]) for tm, k in frames if k < len(mapping) and mapping[k] in drawn]
        if not shown:
            continue
        kind = clip_kind(t["m_Name"], [objs[p].read().m_Name for _, p in shown])
        if kind is None or kind in skip:
            continue
        pinned = take_constants(t)
        if pinned is None or set(pinned) - {POSITION, EULER, SCALE} or any(abs(x) > 1e-3 for x in pinned.get(EULER, ())):
            left.append(t["m_Name"])                      # the donor moves it itself here
            continue
        mc = t["m_MuscleClip"]
        length = mc["m_StopTime"] - mc["m_StartTime"]
        loop = kind in ("idle", "move")
        longest = (idle_time or BREATHS) if kind == "idle" else STILL.get(kind, 0)
        if longest and (length < longest and (loop or kind in STILL)):
            length = longest
        path = movement(kind, [(tm, drawn[p]) for tm, p in shown], length)
        if not path:
            continue
        s, p = (dict(zip("xyz", pinned[a])) if a in pinned else base[f] for a, f in ((SCALE, "m_LocalScale"), (POSITION, "m_LocalPosition")))
        axes = [(POSITION, [[(tm, p["x"] + sign * v[3] * height) for tm, v in path], [(0.0, p["y"])], [(0.0, p["z"])]]),
                (EULER, [[(0.0, 0.0)], [(0.0, 0.0)], [(tm, -sign * v[0]) for tm, v in path]]),
                (SCALE, [[(tm, s["x"] * v[1]) for tm, v in path], [(tm, s["y"] * v[2]) for tm, v in path], [(0.0, s["z"])]])]
        if not add_curves(t, axes, loop):
            left.append(t["m_Name"])
            continue
        if length > mc["m_StopTime"] - mc["m_StartTime"]:
            mc["m_StopTime"] = mc["m_StartTime"] + length
            dc = mc["m_Clip"]["data"]["m_DenseClip"]
            dc["m_FrameCount"] = round(length * dc["m_SampleRate"]) + 2
        if loop:
            mc["m_LoopTime"] = True
        o.save_typetree(t)
        done.append(kind)
    return ([f"eased: {len(done)} clips"] if done else []) + ([f"eased: left as they are: {', '.join(left)}"] if left else [])
