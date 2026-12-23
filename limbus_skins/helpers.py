"""Helper-unit skins: an identity takes a story helper unit's body *and* its skills.

Some story fights give you a helper (Arayashiki Ryōshū in 9-49, A Certain Sinclair,
the Walpurgis Queen of Hatred...). Their bodies were made to be played, so giving an
identity the helper's body together with the helper's own skills works in battle.
(A body alone crashes: the identity's skills ask for motions the body lacks.)

Boss forms go the same way with a boss: the identity wears the boss's own body (its
appearance) and fights with the boss's whole moveset - each skill plays its own motion on the
body made for it (boss_moveset).

This changes skills, so it is a gameplay change: private servers only.
"""
import copy
import json
import math
import re

from .game import _text, lit, unitypy

# Skills (helper or boss) that only work inside their own story fight: they end or stall the battle,
# retreat, or kill the user. Outside it they hang the fight (A Certain Sinclair's S6 waits for
# a "return from the living specimen" that never comes).
STORY_SCRIPTS = ("Retreat", "EndPoint", "DieOnEndSkill", "DoNotEndGame", "EndBattleForcely",
                 "GetImmortalOnlyOnUsingThisSkill")
# ...and ones that lean on their unit's own battle script, which only a helper with "script" brings
UNIT_SCRIPTS = ("CreateMang", "UseMpSelfIfCreateMang")


def _scripts(rec):
    out = set()
    for d in rec.get("skillData", []):
        for a in d.get("abilityScriptList") or []:
            out.add(a.get("scriptName") or "")
        for c in d.get("coinList") or []:
            for a in c.get("abilityScriptList") or []:
                out.add(a.get("scriptName") or "")
    return out


def story_only(rec, script=False):
    """The first ability that ties skill record rec to its own story fight (or, unless
    script, to its unit's own battle script); None when it works anywhere."""
    banned = STORY_SCRIPTS + (() if script else UNIT_SCRIPTS)
    return next((s for s in sorted(_scripts(rec)) if any(b in s for b in banned)), None)


def _attacks(unit, skills):
    """The unit's attack skills that work outside its own fight, lowest tier first."""
    out = []
    for a in lit(unit.get("attributeList")):
        s = skills.get(a["skillId"])
        if s and s.get("skillData") and s["skillData"][0].get("defType", "ATTACK") == "ATTACK" and not story_only(s):
            out.append(s)
    return sorted(out, key=lambda s: s.get("skillTier", 1))


def _power(unit, skills):
    """Enough attacks first (three fill an identity's skills), then the strongest per attack
    (base power + coins): a boss can have a weak tutorial version under the same body."""
    att = _attacks(unit, skills)
    d = [s["skillData"][0] for s in att]
    total = sum(x.get("defaultValue", 0) + sum(c.get("scale", 0) for c in x.get("coinList", [])) for x in d)
    return min(len(att), 3), total / max(1, len(att))


def pick_unit(records, skills, want=None):
    """The boss record to borrow from: the one named `want`, else the strongest."""
    if want is not None:
        return next(r for r in records if r["id"] == want)
    return max(records, key=lambda r: _power(r, skills))


def _coin_cues(rec, n):
    """For n coins of a skill played with rec's animation: each coin's place in it (actionIndex,
    cutsceneStart), as rec's own coins have them at their last uptie. A coin past rec's own goes
    on its last hit: an action number past the motion's hits is an error in the game."""
    cues, own = [{} for _ in range(n)], 0
    for d in rec["skillData"]:
        cl = d.get("coinList") or []
        own = max(own, len(cl))
        for k, c in enumerate(cl[:n]):
            cues[k].update({key: c[key] for key in COIN_CUES if key in c})
    for k in range(own, n):
        last = cues[own - 1].get("actionIndex", cues[own - 1].get("actionindex", own)) if own else 1
        cues[k] = {"actionIndex": last}
    return cues


DEFENSES = ("GUARD", "COUNTER", "EVADE")


def _motion(rec):
    return rec["skillData"][0].get("skillMotion")


DECK = {1: 3, 2: 2, 3: 1}    # copies of a skill in the deck by its tier, as an identity's S1-S3 are


def boss_moveset(identity, unit, skills, motions, pick=None):
    """A boss form: the identity wears the boss's own body (kind "boss") and fights with the boss's
    whole moveset - every attack it has, one per move, in the deck as an identity's own skills are
    (tier 1 three times, tier 2 twice, tier 3 once) - and its defense: its defense skill, else a
    guard, counter or evade it has, else the identity's own where the body can play it. Story-only
    skills and ones whose motion the body lacks (motions: the names of the motions it has) are left
    out. The boss's own skill ids, as a helper skin uses a helper's: their names, icons and text are
    the game's own. Returns (attributeList, defenseSkillIDList). ValueError when the body can't
    carry the identity: nothing to attack or defend with that it can play, hidden skills of the
    identity's it can't play, or a battle script of the identity's own (it would drive a body the
    identity no longer has). pick: just these of the boss's attacks, each dealt by its tier (a boss
    whose every attack plays one motion and picks its weapon itself: Index Father, Roland's body)."""
    if identity.get("unitScriptID"):
        raise ValueError(f"identity {identity['id']} has its own battle script ({identity['unitScriptID']}), "
                         "which would drive a body it no longer has - pick an identity without one")
    hidden = [a["skillId"] for a in lit(identity.get("attributeList")) if not a.get("number", 1)]
    if any(i in skills and _motion(skills[i]) not in motions for i in hidden):
        raise ValueError(f"identity {identity['id']} has hidden skills its new body can't play")
    listed = [a["skillId"] for a in lit(unit.get("attributeList"))]
    playable = [skills[i] for i in listed if i in skills and skills[i].get("skillData")
                and skills[i]["skillData"][0].get("defType", "ATTACK") == "ATTACK" and not story_only(skills[i])
                and _motion(skills[i]) in motions]
    if pick:                                        # the attacks the skin names, in its order
        missing = [i for i in pick if i not in {x["id"] for x in playable}]
        if missing:
            raise ValueError(f"unit {unit['id']} can't deal {missing} on this body (not its attacks, story-only, "
                             "or a motion the body lacks)")
        attrs = [{"skillId": i, "number": DECK.get(skills[i].get("skillTier", 1), 1)} for i in pick]
    else:
        attrs, moves = [], set()
        for s in playable:
            if _motion(s) not in moves:             # a move it plays already: once is its moveset
                moves.add(_motion(s))
                attrs.append({"skillId": s["id"], "number": DECK.get(s.get("skillTier", 1), 1)})
        tiers = {skills[a["skillId"]].get("skillTier", 1) for a in attrs}
        for s in playable:                          # a boss that plays all its tiers with one move (Rien)
            if s.get("skillTier", 1) not in tiers:  # still deals each tier: its first skill of that tier
                tiers.add(s.get("skillTier", 1))
                attrs.append({"skillId": s["id"], "number": DECK.get(s.get("skillTier", 1), 1)})
    if not attrs:
        raise ValueError(f"unit {unit['id']} has no attack its body can play")
    theirs = [skills.get(i) for i in list(lit(unit.get("defenseSkillIDList"))) + listed]
    guard = next((s for s in theirs if s and s.get("skillData") and s["skillData"][0].get("defType") in DEFENSES
                  and not story_only(s) and _motion(s) in motions), None)
    if guard is not None:
        return attrs, [guard["id"]]
    own = [g for g in lit(identity.get("defenseSkillIDList")) if g in skills and _motion(skills[g]) in motions]
    if not own:
        raise ValueError(f"unit {unit['id']} has no defense its body can play, nor does the identity")
    return attrs, own


def helper_kit(identity, helper, skills, script=False, motions=None):
    """(attributeList, defenseSkillIDList, [(skill id, why) dropped]) for an identity taking
    a helper's kit: the helper's skills minus the story-only ones (and those needing its
    battle script, unless that comes along) and, given the helper body's motion names, those
    it has no motion for (a helper's story script can lend it another body; the sinner's
    can't). A helper without a defense skill leaves the identity its own, where the helper's
    body has the motion (without motions: Default, or one its kept skills use). Raises
    ValueError when nothing usable is left to attack or defend with."""
    attrs, dropped = [], []
    for a in lit(helper.get("attributeList")):
        rec = skills.get(a["skillId"])
        why = "not in the skill data" if rec is None else story_only(rec, script)
        if not why and motions is not None and _motion(rec) not in motions:
            why = f"its body has no {_motion(rec)} motion"
        if why:
            dropped.append((a["skillId"], why))
        else:
            attrs.append(a)
    if not attrs:
        raise ValueError(f"helper {helper['id']} has no skills that work outside its story fight")
    can = motions if motions is not None else (
        {"Default"} | {skills[a["skillId"]]["skillData"][0].get("skillMotion") for a in attrs})
    guard = [g for g in lit(helper.get("defenseSkillIDList")) if g in skills and (motions is None or _motion(skills[g]) in can)]
    if not guard:
        guard = [g for g in lit(identity.get("defenseSkillIDList"))
                 if g in skills and skills[g]["skillData"][0].get("skillMotion") in can]
    if not guard:
        raise ValueError(f"helper {helper['id']}: no defense its body can play, nor does the identity have one")
    return attrs, guard, dropped


def _record(sid, skills, base):
    """A copy of skill sid to edit, on top of edits already made to it (base)."""
    return copy.deepcopy((base or {}).get(sid) or skills[sid])


def recolor_skills(identity, skills, sins, base=None):
    """{skill id: new record}: the identity's skill n (1-based, as listed; "defense" for its
    defense skills, "all" for every skill) takes sin sins[n] ("SHAMROCK" is green) at every
    uptie that names one."""
    mine = [a["skillId"] for a in lit(identity.get("attributeList"))]
    guard = list(lit(identity.get("defenseSkillIDList")))
    out = {}
    for n, sin in sins.items():
        ids = mine + guard if n == "all" else guard if n == "defense" else [mine[int(n) - 1]]
        for sid in ids:
            rec = _record(sid, skills, {**(base or {}), **out})
            for d in rec["skillData"]:
                if "attributeType" in d or d is rec["skillData"][0]:
                    d["attributeType"] = sin
            out[rec["id"]] = rec
    return out


def all_skill_ids(identity):
    """Every skill id of the identity, attacks then defense ("green_coins": its coins draw green
    whatever its sin)."""
    return [a["skillId"] for a in lit(identity.get("attributeList"))] + list(lit(identity.get("defenseSkillIDList")))


def green_ids(recoloured):
    """The skill ids among recolor_skills' output that are now Gluttony: their coins draw green
    too (myosotis's GreenCoinsPatch, told through the helpers manifest)."""
    return sorted(i for i, rec in recoloured.items() if rec["skillData"][0].get("attributeType") == "SHAMROCK")


SINS = ("CRIMSON", "SCARLET", "AMBER", "SHAMROCK", "AZURE", "INDIGO", "VIOLET")
ATK = ("SLASH", "PENETRATE", "HIT")
COIN_CUES = ("actionIndex", "actionindex", "cutsceneStart")    # a coin's place in its animation


def _effects(v):
    """A move's onUse/onHit: one effect, or a list of them."""
    return [v] if isinstance(v, dict) else list(v or [])


def _round(spec, on_use):
    """0 = this turn, 1 = next turn; on use, next turn unless the effect says otherwise."""
    return int(spec.get("activeRound", 1 if on_use else 0))


def _buff(spec, script, target):
    return {"scriptName": script,
            "buffData": {"buffKeyword": spec["buffKeyword"], "target": spec.get("target", target), "buffOwner": "",
                         "stack": int(spec.get("stack", 1)), "turn": int(spec.get("turn", 0)),
                         "activeRound": _round(spec, script == "GiveBuffOnUse")}}


def _on(effect, n):
    """The coins (1-based) an onHit effect goes on: its own "coins", else all n."""
    return effect.get("coins") or range(1, n + 1)


def _raw_scripts(n, scripts, mine):
    """A move's "scripts" as the skill record holds them; "@n" becomes the id of skill n."""
    out = []
    for one in scripts or []:
        if not isinstance(one, dict) or not re.fullmatch(r"[A-Za-z0-9_]{1,120}", str(one.get("scriptName", ""))):
            raise ValueError(f"skill {n}: every script needs a scriptName")
        one = copy.deepcopy(one)
        to = one.get("value")
        if isinstance(to, str):
            if not re.fullmatch(r"@[1-9]\d?", to) or int(to[1:]) > len(mine):
                raise ValueError(f"skill {n}: {to!r} isn't one of its own skills (@1-@{len(mine)})")
            one["value"] = mine[int(to[1:]) - 1]
        out.append(one)
    return out


def move_skills(identity, skills, moves, base=None):
    """{skill id: new record}: skill n of the identity rewritten from plain data - sin,
    attack type, base power, coins, and the game's own buff abilities on use and on hit:
    {"attributeType", "atkType", "defaultValue", "coins": [scale...], "onUse": ..., "onHit": ...},
    each of onUse/onHit one effect {"buffKeyword", "stack", "turn", "activeRound", "target"} or a
    list of them. An onHit effect goes on every coin, or only on those in its "coins" (1-based).
    n is "1", "2"... or "defense" (its first defense skill; a guard keeps its defType). Motions
    and the uptie shell stay the identity's; every uptie plays the same skill. The coin count
    stays the identity's own: each coin is a hit in its animation, and a different count stalls
    it (ValueError) - unless the move names its "motion", one its body was made for coin by coin
    (ownbody.fit_kit's timelines): then any count, coin n on that motion's timeline n. "super": true
    (or a list of coins) makes coins unbreakable, as the game's own super coins.
    "weight": n - it strikes up to n targets (1-9; the game's attack weight). A skill that strikes
    at random among its targets (the game's isRandomAreaAttack, as Rien's 9-coin special) keeps the
    game's own DealRandomTargetAmongTargetsMTFirst: the first coin on the main target, the rest at random.
    "becomes": {"skill": m, "buff": keyword, "stack": k} - before a turn, with k or more of that
    buff on the unit, the card in hand turns into skill m (the game's own
    ChangeSkillOnBeforeTurnViaBuffCheck: a chain of skills, each one step on). "clears": [keyword...]
    - those buffs are gone when the skill ends (ForceToDestroyBuffOnEndSkill: the chain starts over).
    "scripts": [{"scriptName", ...}] - more of the game's own skill abilities, as its data writes them
    ("value": "@n" is this identity's own skill n); "coin_scripts": {"n" or "all": [the same]} on its
    coins; "level": its level over the unit's (skillLevelCorrection); "volley": true - its coins strike
    at random among its targets; "close": "FAR" - it strikes from where the unit stands ("NEAR": it steps in),
    "range": 1-20, how far off; "duel": false - it can't clash."""
    mine = [a["skillId"] for a in lit(identity.get("attributeList"))]
    guard = list(lit(identity.get("defenseSkillIDList")))
    out = {}
    for n, m in moves.items():
        if n == "defense" and not guard:
            raise ValueError("the identity has no defense skill to rewrite")
        coins = m.get("coins") or []
        if not 1 <= len(coins) <= 10 or not all(isinstance(c, int) and 0 <= c <= 30 for c in coins):
            raise ValueError(f"skill {n}: coins must be 1 to 10 scales of 0-30")
        if m.get("attributeType", "CRIMSON") not in SINS or m.get("atkType", "SLASH") not in ATK:
            raise ValueError(f"skill {n}: unknown sin or attack type")
        if not 0 <= int(m.get("defaultValue", 0)) <= 999:
            raise ValueError(f"skill {n}: base power must be 0-999")
        uses, hits = _effects(m.get("onUse")), _effects(m.get("onHit"))
        if not all(isinstance(e, dict) and e.get("buffKeyword") for e in uses + hits):
            raise ValueError(f"skill {n}: every effect needs a buffKeyword")
        if not all(isinstance(k, int) and 1 <= k <= len(coins) for h in hits for k in _on(h, len(coins))):
            raise ValueError(f"skill {n}: onHit coins must be among 1-{len(coins)}")
        becomes = m.get("becomes")
        if becomes is not None:
            to = str(becomes.get("skill", ""))
            if not (to.isdigit() and 1 <= int(to) <= len(mine)) or to == n or not becomes.get("buff") \
                    or not 0 <= int(becomes.get("stack", 1)) <= 99:
                raise ValueError(f"skill {n}: becomes needs a skill of its own (1-{len(mine)}, not itself), a buff and a stack")
        if not all(isinstance(k, str) and k for k in m.get("clears") or []):
            raise ValueError(f"skill {n}: clears is a list of buff keywords")
        if "weight" in m and (not isinstance(m["weight"], int) or isinstance(m["weight"], bool) or not 1 <= m["weight"] <= 9):
            raise ValueError(f"skill {n}: weight is 1-9 targets")
        if "level" in m and (not isinstance(m["level"], int) or isinstance(m["level"], bool) or not -20 <= m["level"] <= 20):
            raise ValueError(f"skill {n}: level is -20..20")
        if m.get("close", "NEAR") not in ("NEAR", "FAR"):
            raise ValueError(f"skill {n}: close is NEAR or FAR")
        if "range" in m and (not isinstance(m["range"], int) or isinstance(m["range"], bool) or not 1 <= m["range"] <= 20):
            raise ValueError(f"skill {n}: range is 1-20")
        more = _raw_scripts(n, m.get("scripts"), mine)
        by_coin = {}
        for at, those in (m.get("coin_scripts") or {}).items():
            if at != "all" and not (at.isdigit() and 1 <= int(at) <= len(coins)):
                raise ValueError(f"skill {n}: coin_scripts are for coins 1-{len(coins)} or all")
            for k in range(1, len(coins) + 1) if at == "all" else [int(at)]:
                by_coin.setdefault(k, []).extend(_raw_scripts(n, those, mine))
        rec = _record(guard[0] if n == "defense" else mine[int(n) - 1], skills, base)
        shell = rec["skillData"][0]
        if "level" in m:
            shell["skillLevelCorrection"] = m["level"]
        if "volley" in m:
            shell["isRandomAreaAttack"] = bool(m["volley"])
        for k, field in (("close", "parryingCloseType"), ("range", "range"), ("duel", "canDuel")):
            if k in m:
                shell[field] = bool(m[k]) if k == "duel" else m[k]
        own = len(shell.get("coinList") or [])
        if own and len(coins) != own and not m.get("motion"):
            raise ValueError(f"skill {n}: {len(coins)} coins, but its animation has {own} - keep {own}")
        if m.get("motion"):                         # a motion of the body's own making: coin n plays its timeline n
            if not re.fullmatch(r"S\d{1,2}|Default|Guard|Special[123]", m["motion"]):
                raise ValueError(f"skill {n}: motion {m['motion']!r} isn't one of a body's")
            shell["skillMotion"] = m["motion"]
            if shell.get("specialDuelIndex"):       # a clash timeline of the body it was made for, not this one's
                shell["specialDuelIndex"] = 0
        for k in ("attributeType", "atkType"):
            if k in m:
                shell[k] = m[k]
        shell["defaultValue"] = int(m.get("defaultValue", shell.get("defaultValue", 3)))
        spread = shell.get("isRandomAreaAttack") and m.get("weight", shell.get("targetNum", 1)) > 1
        shell["abilityScriptList"] = ([{"scriptName": "DealRandomTargetAmongTargetsMTFirst"}] if spread else []) \
            + [_buff(u, "GiveBuffOnUse", "Self") for u in uses]
        if becomes is not None:                     # the next skill of its chain
            shell["abilityScriptList"].append({"scriptName": "ChangeSkillOnBeforeTurnViaBuffCheck",
                                               "value": mine[int(becomes["skill"]) - 1],
                                               "buffData": {"buffKeyword": becomes["buff"], "buffOwner": "Self",
                                                            "stack": int(becomes.get("stack", 1)), "turn": 0}})
        for kw in m.get("clears") or []:            # its chains start over
            shell["abilityScriptList"].append({"scriptName": "ForceToDestroyBuffOnEndSkill",
                                               "buffData": {"buffKeyword": kw, "target": "Self"}})
        shell["abilityScriptList"].extend(more)
        cues = ([{"actionIndex": k} for k in range(1, len(coins) + 1)] if m.get("motion")
                else _coin_cues(rec, len(coins)))   # which hit of the animation each coin plays
        unbreakable = set(_on({"coins": m["super"]} if isinstance(m.get("super"), list) else {}, len(coins))
                          if m.get("super") else [])
        shell["coinList"] = [dict(cues[k - 1], operatorType="ADD", scale=c,
                                  **({"grade": 2, "color": "GREY"} if k in unbreakable else {}),
                                  abilityScriptList=([{"scriptName": "SuperCoin"}] if k in unbreakable else [])
                                  + [_buff(h, "GiveBuffOnSucceedAttack", "Target") for h in hits if k in _on(h, len(coins))]
                                  + copy.deepcopy(by_coin.get(k, [])))
                             for k, c in enumerate(coins, 1)]
        if "weight" in m:
            shell["targetNum"] = m["weight"]
        shell["gaksungLevel"] = 1
        rec["skillData"] = [shell]
        out[rec["id"]] = rec
    return out


def _line(when, effect, own):
    """One effect in the game's own words: "[WhenUse] Gain 2 [Agility] next turn"."""
    kw, stack, turn = effect["buffKeyword"], int(effect.get("stack", 1)), int(effect.get("turn", 0))
    amount = (f"{stack} [{kw}] and +{turn} [{kw}] Count" if stack and turn else
              f"+{turn} [{kw}] Count" if turn else f"{stack} [{kw}]")
    later = " next turn" if _round(effect, when == "WhenUse") == 1 else ""
    target = effect.get("target", own)
    verb = "Gain" if target == "Self" else "Apply" if target == "EveryAlly" else "Inflict"
    return f"[{when}] {verb} {amount}{' to all allies' if target == 'EveryAlly' else ''}{later}"


def describe_move(m):
    """(desc, [line per coin]): a move_skills move's effects in the game's own words, as its
    text shows them - on use in the skill's description, on hit on each coin."""
    n = len(m.get("coins") or [])
    hits = _effects(m.get("onHit"))
    after = [f"[AfterAttack] Lose all [{kw}]" for kw in m.get("clears") or []]
    return ("\n".join([_line("WhenUse", u, "Self") for u in _effects(m.get("onUse"))] + after),
            ["\n".join(_line("OnSucceedAttack", h, "Target") for h in hits if k in _on(h, n)) for k in range(1, n + 1)])


def skill_texts(identity, skills, texts, moves=None):
    """{skill id: {"name", "desc", "flavor", "coins": [line per coin]}}: what myosotis's
    SkillTextPatch shows for skill n ("1", "2"... or "defense", as in move_skills) instead of the
    game's own text. A moved skill's desc and coin lines describe its move (describe_move) unless
    the skin's text gives them; a text's "note" goes before the move's own lines. desc, flavor and every coin line the skill has are always there
    ("" blanks the old line, which would describe the old skill); a name not given keeps the old one.
    A text with "keep" (and no move) keeps the game's desc and coin lines unless it writes its own."""
    mine = [a["skillId"] for a in lit(identity.get("attributeList"))]
    guard = list(lit(identity.get("defenseSkillIDList")))
    moves = moves or {}
    out = {}
    for n in list(moves) + [n for n in texts if n not in moves]:
        t = texts.get(n) or {}
        if n == "defense" and not guard:
            raise ValueError("the identity has no defense skill to name")
        sid = guard[0] if n == "defense" else mine[int(n) - 1]
        have = len(skills[sid]["skillData"][0].get("coinList") or [])
        desc, lines = describe_move(moves[n]) if n in moves else ("", [])
        if t.get("note"):                           # a line of the skin's own before the move's
            desc = "\n".join(x for x in (t["note"], desc) if x)
        lines = list(t["coins"]) if "coins" in t else lines
        if len(lines) > have:
            raise ValueError(f"skill {n}: {len(lines)} coin lines, but it has {have} coins")
        if t.get("keep") and n not in moves:       # a new name and flavour; what it does in the game's own words
            out[sid] = {**({"name": t["name"]} if t.get("name") else {}), "flavor": t.get("flavor", ""),
                        **({"desc": t["desc"]} if "desc" in t else {}), **({"coins": lines} if "coins" in t else {})}
            continue
        out[sid] = {**({"name": t["name"]} if t.get("name") else {}),
                    "desc": t.get("desc", desc), "flavor": t.get("flavor", ""), "coins": lines + [""] * (have - len(lines))}
    return out


def edit_stats(rec, stats):
    """Set an identity record's HP ("hp": its base HP; "growth": its HP per level, else kept), Speed
    ("speed": [min, max] at every uptie), resistances ("resist": {"SLASH"|"PENETRATE"|"HIT":
    multiplier 0.25-2.0}, the others kept) and defense level offset ("def": -20..20), in place
    and in the record's own encoding."""
    def put(key, change):
        old = rec.get(key)
        new = change(lit(old) if isinstance(old, str) else old)
        rec[key] = str(new) if isinstance(old, str) else new
    if "hp" in stats:
        if not 1 <= int(stats["hp"]) <= 9999:
            raise ValueError("hp must be 1-9999")
        put("hp", lambda hp: dict(hp or {}, defaultStat=int(stats["hp"])))
    if "growth" in stats:
        if isinstance(stats["growth"], bool) or not isinstance(stats["growth"], (int, float)) or not 0 <= stats["growth"] <= 200:
            raise ValueError("growth must be 0-200")
        put("hp", lambda hp: dict(hp or {}, incrementByLevel=float(stats["growth"])))
    if "speed" in stats:
        lo, hi = (int(v) for v in stats["speed"])
        if not 1 <= lo <= hi <= 99:
            raise ValueError("speed must be [min, max] with 1 <= min <= max <= 99")
        put("minSpeedList", lambda old: [lo] * max(1, len(old or [])))
        put("maxSpeedList", lambda old: [hi] * max(1, len(old or [])))
    if "resist" in stats:
        want = stats["resist"]
        if not isinstance(want, dict) or not want or not set(want) <= {"SLASH", "PENETRATE", "HIT"}:
            raise ValueError('resist must map SLASH, PENETRATE and/or HIT to a multiplier')
        if not all(isinstance(v, (int, float)) and 0.25 <= v <= 2.0 for v in want.values()):
            raise ValueError("resist multipliers must be 0.25-2.0")

        def resist(old):
            info = dict(old or {})
            have = {r.get("type"): r for r in info.get("atkResistList") or []}
            for t, v in want.items():
                have[t] = dict(have.get(t, {}), type=t, value=v)
            info["atkResistList"] = [have[t] for t in ("SLASH", "PENETRATE", "HIT") if t in have]
            return info
        put("resistInfo", resist)
    if "def" in stats:
        if not isinstance(stats["def"], int) or not -20 <= stats["def"] <= 20:
            raise ValueError("def must be a whole number -20..20")
        put("defCorrection", lambda old: stats["def"])


# Balance, then buffs (2026-11-30, friend: "make it so ids are balanced/slightly op ... a segment in
# the menu called buff ... you can set all the multiplyers"). Every identity a build makes or
# changes, while its skin is on, is first held to the game's own ranges (BALANCE: a kit's hand-set
# numbers can be anything), then given the player's buffs (BUFFS: slightly over the game's own by
# default; `limbus-skins buffs` and the menu's Buffs page change them, globally or per identity).
# Its own skills (written by this build, never a stock skill another identity also uses) get the
# same: base power and coins held to the game's ranges - a skill with many coins gets smaller ones -
# then +power and +coin. skins.json "broken": false on a skin spares it (as its mod made it).
BALANCE = {"hp": 90, "growth": 3.2, "speed": [5, 8], "def": [-5, 4], "resist": 0.5,
           "power": 6, "coin": 5, "coins": 18}
BUFFS = {"hp": 1.2, "speed": 1, "power": 1, "coin": 1, "resist": 1.0, "stagger": "normal", "balance": True}
BUFF_RANGE = {"hp": (0.5, 10.0), "speed": (-3, 20), "power": (-5, 50), "coin": (-3, 20), "resist": (0.25, 2.0)}
STAGGER = ("normal", "low", "none")          # the game's own thresholds; one at 1% HP; never staggered
BROKEN = BUFFS                               # the old name (a build's settings, as rewrite_static takes them)
broken_count = [0, 0]   # (identities, skills) the last rewrite_static buffed, for the build's log


def buffs_valid(b):
    """b (a buffs dict, partial or whole) with every value in range; ValueError when one isn't."""
    out = {}
    for k, v in b.items():
        if k in BUFF_RANGE:
            lo, hi = BUFF_RANGE[k]
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
                raise ValueError(f"buff {k} must be a number {lo}..{hi}")
            out[k] = int(v) if isinstance(lo, int) else float(v)
        elif k == "stagger":
            if v not in STAGGER:
                raise ValueError(f"buff stagger must be one of {', '.join(STAGGER)}")
            out[k] = v
        elif k == "balance":
            if not isinstance(v, bool):
                raise ValueError("buff balance must be true or false")
            out[k] = v
        elif k == "per":
            if not isinstance(v, dict):
                raise ValueError("buff per must map identity ids to buffs")
            out[k] = {int(i): buffs_valid(x) for i, x in v.items()}
        else:
            raise ValueError(f"no buff called {k}")
    return out


def _put(rec, key, change):
    """rec[key] changed in the record's own encoding (some fields are Python-literal strings)."""
    old = rec.get(key)
    new = change(lit(old) if isinstance(old, str) else copy.deepcopy(old))
    rec[key] = str(new) if isinstance(old, str) else new


def break_identity(rec, b=BUFFS):
    """One identity record balanced (b["balance"]) and buffed, in place."""
    b = dict(BUFFS, **b)
    cap = BALANCE if b.get("balance", True) else None
    if rec.get("hp") is not None:
        def hp(h):
            base, grow = float(h.get("defaultStat", 0)), float(h.get("incrementByLevel", 0))
            if cap:
                base, grow = min(base, cap["hp"]), min(grow, cap["growth"])
            return dict(h, defaultStat=max(1, min(9999, int(round(base * b["hp"])))), incrementByLevel=round(grow * b["hp"], 2))
        _put(rec, "hp", hp)
    for key, top in (("minSpeedList", 0), ("maxSpeedList", 1)):
        if rec.get(key) is not None:
            _put(rec, key, lambda old, top=top: [max(1, min(99, (min(int(x), cap["speed"][top]) if cap else int(x)) + b["speed"]))
                                                 for x in old or []])
    if cap and rec.get("defCorrection") is not None:
        _put(rec, "defCorrection", lambda d: max(cap["def"][0], min(cap["def"][1], int(d))))
    if rec.get("resistInfo") is not None:
        def resist(r):
            r = dict(r or {})
            r["atkResistList"] = [dict(x, value=round(max(0.25, min(2.0, (max(cap["resist"], float(x.get("value", 1))) if cap
                                                                         else float(x.get("value", 1))) * b["resist"])), 2))
                                  for x in r.get("atkResistList") or []]
            return r
        _put(rec, "resistInfo", resist)
    if rec.get("breakSection") is not None and b["stagger"] != "normal":
        _put(rec, "breakSection", lambda bs: dict(bs or {}, sectionList=[1] if b["stagger"] == "low" else []))


def break_skill(rec, b=BUFFS):
    """One skill record balanced and buffed, in place: every level that sets base power is held to
    the game's range and gets +power; every adding coin likewise, with +coin (a skill with many
    coins gets smaller ones: their sum stays within the range; a multiplying coin is left)."""
    b = dict(BUFFS, **b)
    cap = BALANCE if b.get("balance", True) else None

    def levels(data):
        for lvl in data or []:
            if "defaultValue" in lvl:
                v = int(lvl["defaultValue"])
                lvl["defaultValue"] = max(0, (min(v, cap["power"]) if cap else v) + b["power"])
            coins = [c for c in lvl.get("coinList") or [] if "scale" in c and c.get("operatorType", "ADD") == "ADD"]
            per = max(1, min(cap["coin"], cap["coins"] // max(1, len(coins)))) if cap else None
            for coin in coins:
                v = int(coin["scale"])
                coin["scale"] = max(0, (min(v, per) if cap else v) + b["coin"])
        return data
    _put(rec, "skillData", levels)


# Black coins (the Black Silence's): the game destroys a losing coin when the winner's coin grade beats
# its own (CoinColor_GOLD: winner >= loser; GREY/GREEN/PURPLE: winner > loser - read from 1.120's code,
# CoinModel.CheckDestroy / BattleActionModel.CheckCoinDestroy). No coin of the game's goes past grade 2
# (a super coin), so a coin at BLACK_GRADE breaks every coin it beats and is never broken itself; the
# client patch also has it swallow every coin the loser has left (myosotis CoinsPatch).
BLACK_GRADE = 9


def black_coins(data):
    """A skill's skillData with every coin at BLACK_GRADE (the levels that list their coins). A coin's
    abilities are asked for its grade first (CoinModel.GetCoinGrade), so a SuperCoin ability (grade 2)
    and its grey colour go: the black coin is harder than any super coin."""
    for lvl in data or []:
        for coin in lvl.get("coinList") or []:
            coin["grade"] = BLACK_GRADE
            if coin.get("color") == "GREY":
                coin.pop("color")
            if coin.get("abilityScriptList"):
                coin["abilityScriptList"] = [a for a in coin["abilityScriptList"]
                                             if not (isinstance(a, dict) and a.get("scriptName") == "SuperCoin")]
    return data


def skill_refs(rec):
    """Every skill id an identity or skin record deals: its attributes, defense skills, skin list."""
    out = [a.get("skillId") for a in lit(rec.get("attributeList"))]
    out += list(lit(rec.get("defenseSkillIDList")))
    out += [a.get("skillId") for a in lit(rec.get("skillDataList"))]
    return {i for i in out if isinstance(i, int)}


def break_records(lists, ids, ours, b=BUFFS):
    """lists = {"personality": [...], "skin": [...], "skill": [...]} (records, changed in place);
    ids: the identities to break; ours: the skill ids this build wrote. Returns (identities, skills)
    broken: only skills both ours and dealt by one of those identities (a fight's enemy skills are
    ours too, and stay as they are)."""
    key = {"personality": "id", "skin": IDENTITY_KEYS["skin"]}
    per = {int(i): x for i, x in (b.get("per") or {}).items()}
    base = {k: v for k, v in b.items() if k != "per"}
    used, broke = {}, set()                 # skill id -> the buffs of the first identity dealing it
    for kind in ("personality", "skin"):
        for rec in lists.get(kind, []):
            rid = rec.get(key[kind], rec.get("id"))
            if rid in ids:
                mine = dict(base, **per.get(rid, {}))
                for sid in skill_refs(rec):
                    used.setdefault(sid, mine)
                if kind == "personality":
                    break_identity(rec, mine)
                    broke.add(rid)
    skills = set()
    for rec in lists.get("skill", []):
        if rec.get("id") in used and rec.get("id") in ours:
            break_skill(rec, used[rec["id"]])
            skills.add(rec["id"])
    return sorted(broke), sorted(skills)


# Identities of our own: a new id cloned from an existing identity, in every table the client
# keys by identity (the record, its skin, passives, voice, card thumbnail, art offsets).
IDENTITY_KEYS = {"personality": "id", "skin": "skinId", "personality-passive": "personalityID",
                 "personality-voice": "personalityId", "personality-cg-thumbnail": "personalityId"}


# The range an identity's skills are held to: {copies in the deck: (lowest, highest) power with every
# coin heads}, read off the game's own identities.
LEVELS = {3: (8, 18), 2: (10, 22), 1: (12, 30)}
GUARD_LEVELS = (8, 22)
LEVEL_FROM = 60                             # an evened copy is <identity><nn>, nn counted on from here


def top_power(rec):
    """A skill's power with every coin heads at its last level, or None for one that deals none."""
    base, coins, lit_ = 0, [], lit(rec.get("skillData")) or []
    for lvl in lit_:                        # a level lists only what changes from the one before
        base = lvl["defaultValue"] if lvl.get("defaultValue") is not None else base
        if lvl.get("coinList"):
            old = coins
            coins = [(c.get("operatorType", "ADD"), c["scale"] if c.get("scale") is not None else (old[i][1] if i < len(old) else 0))
                     for i, c in enumerate(lvl["coinList"])]
    power = int(base) + sum(int(n) for op, n in coins if op == "ADD" and int(n) > 0)
    return power if coins and power > 0 else None


def scale_skill(rec, to):
    """Skill record `rec` with its base and coin power scaled alike at every level, `to` its power with
    every coin heads (top_power); coins, effects and colours as they were."""
    by = to / top_power(rec)

    def level(data):
        rows = lit(data)
        for lvl in rows:
            for holder, key in [(lvl, "defaultValue")] + [(c, "scale") for c in lvl.get("coinList") or []
                                                          if c.get("operatorType", "ADD") in ("ADD", "SUB")]:
                n = holder.get(key)
                if n:
                    holder[key] = int(math.copysign(max(1, round(abs(int(n)) * by)), int(n)))
        return rows
    out = copy.deepcopy(rec)
    out["skillData"] = level(out["skillData"])
    off = to - top_power(out)               # what rounding left goes on the base
    for lvl in out["skillData"]:
        if lvl.get("defaultValue") is not None:
            lvl["defaultValue"] = max(0, int(lvl["defaultValue"]) + off)
    return out


def level_kits(lists, ids, ours, own_text=()):
    """Hold every skill the identities `ids` are dealt to LEVELS. lists: as break_records'; ours: skill
    ids this build wrote (balanced already). A skill out of range becomes the identity's own copy,
    scaled as a whole: the game's record stays as it is, other units fight with it. A hidden skill
    (0 in the deck) is left: a script turns a card into it by its id. The identity and skin records
    are pointed at the copies in place; the skin keeps the old ids too, for a script that names one.
    A skill in ours that is too weak is scaled where it stands (and comes back as its own copy). Returns ([new skill records], {new id: old id})."""
    skills = {r["id"]: r for r in lists.get("skill", [])}       # own_text: skills with words of our own
    skins = {r[IDENTITY_KEYS["skin"]]: r for r in lists.get("skin", []) if IDENTITY_KEYS["skin"] in r}
    made, came = [], {}
    for rec in lists.get("personality", []):
        if rec.get("id") not in ids:
            continue
        dealt = [(a["skillId"], a.get("number", 1)) for a in lit(rec.get("attributeList"))]
        tops = {i: top_power(skills[i]) for i, _ in dealt if i in skills}
        counts = {n for _, n in dealt if n}
        if len(counts) == 1 and len(dealt) > 1:     # every skill once each: ranked by power instead
            order = sorted((i for i, n in dealt if n and tops.get(i)), key=lambda i: tops[i])
            half = (len(order) + 1) // 2
            dealt = [(i, 0 if not n or i not in order else 3 if order.index(i) < half else 1 if i == order[-1] else 2)
                     for i, n in dealt]
        want = {i: LEVELS[min(n, 3)] for i, n in reversed(dealt) if n}
        for i in lit(rec.get("defenseSkillIDList")):
            if i in skills:
                tops[i] = top_power(skills[i])
                want[i] = GUARD_LEVELS
        ids_, nn = {}, LEVEL_FROM
        for i, (low, high) in sorted(want.items()):
            top = tops.get(i)
            if not top or low - 1 <= top <= high + 1:
                continue
            if i in ours:                           # its own already: only ever too weak (BALANCE caps it)
                if top < low:
                    skills[i]["skillData"] = scale_skill(skills[i], low)["skillData"]
                    came.setdefault(i, i)
                continue
            while rec["id"] * 100 + nn in skills:
                nn += 1
            fresh = own_skill(scale_skill(skills[i], low if top < low else high), rec["id"] * 100 + nn, i in own_text)
            ids_[i] = fresh["id"]
            skills[fresh["id"]] = fresh
            made.append(fresh)
            came[fresh["id"]] = i
        if ids_:
            for k, v in with_own_skills(rec, ids_).items():
                rec[k] = str(v) if isinstance(rec.get(k), str) else v
            skin = skins.get(rec["id"])
            if skin and skin.get("skillDataList"):
                old = lit(skin["skillDataList"])
                moved = old + [dict(d, skillId=ids_[d["skillId"]]) for d in old if d.get("skillId") in ids_]
                skin["skillDataList"] = str(moved) if isinstance(skin["skillDataList"], str) else moved
    return made, came


def skin_skills(attrs, guard, skills):
    """An identity's skin record's skillDataList for these skills: the game deals a unit its
    skills from its skin's list, not from the identity record's - a kit written only into the
    identity record never reaches the fight (Vergilius dealt nothing but his counter)."""
    out, seen = [], set()
    for sid in [a["skillId"] for a in attrs] + list(guard):
        if sid in seen or sid not in skills:
            continue
        seen.add(sid)
        first = skills[sid]["skillData"][0]
        out.append({"skillId": sid, "actionScript": first.get("actionScript", "") or "",
                    "skillMotion": first.get("skillMotion") or "S1", "defType": first.get("defType") or "ATTACK"})
    return out


def own_skill_ids(base_rec, new, have):
    """{the base identity's skill id: a new id for identity `new`'s own copy of it}, the way the
    game numbers skills (<identity><nn>): the base's own nn where the skill is the base's,
    counted on from 91 for one it borrows. ValueError when a new id is taken (have: every skill id)."""
    base = base_rec["id"]
    old = [a["skillId"] for a in lit(base_rec.get("attributeList"))] + list(lit(base_rec.get("defenseSkillIDList")))
    out, spare = {}, 91
    for sid in old:
        if sid in out:
            continue
        if sid // 100 == base:
            out[sid] = new * 100 + sid % 100
        else:
            out[sid] = new * 100 + spare
            spare += 1
    taken = sorted(n for n in out.values() if n in have)
    if taken or len(set(out.values())) != len(out):
        raise ValueError(f"identity {new}'s own skill ids are taken: {taken or 'they collide'}")
    return out


def pattern_skills(pattern):
    """Every skill id an enemy's patternList names (-1, an empty slot, left out)."""
    out = set()
    for p in lit(pattern) or []:
        for sl in p.get("slotList", []) if isinstance(p, dict) else []:
            for par in sl.get("skillParentList", []):
                for c in par.get("skillChildList", []):
                    sid = c.get("skillID")
                    if isinstance(sid, int) and sid > 0:
                        out.add(sid)
    return out


def remap_pattern(pattern, ids):
    """An enemy's patternList (the skill it reaches for, slot by slot, turn by turn) with every skill
    id named in it moved to ids[id] - its own copies - and ValueError for any it doesn't have: a
    unit reaching for a skill it lacks stalls its turn (Twilight's birds froze the fight on it).
    -1 (an empty slot) stays. The pattern keeps its own encoding (a Python-literal string or not)."""
    rows = lit(pattern)
    if not rows:
        return pattern
    out = copy.deepcopy(rows)
    for p in out:
        for sl in p.get("slotList", []):
            for par in sl.get("skillParentList", []):
                for c in par.get("skillChildList", []):
                    sid = c.get("skillID")
                    if sid is None or sid == -1:
                        continue
                    if sid not in ids:
                        raise ValueError(f"its pattern reaches for skill {sid}, which it doesn't have")
                    c["skillID"] = ids[sid]
    return str(out) if isinstance(pattern, str) else out


def extra_skills(skin, own_rec, have, own_ids=None):
    """[(n, the own skill it starts as a copy of, its new id)] for a skin's moves past its own
    record's skills ("4", "5"... after three): skills of its own beyond its base's, numbered
    <identity><20 + n>. A move's "copy": "<m>" names the skill it copies (default "1"), or a skill's
    id: a base skill's (one its record leaves out too) its own copy of (own_ids: {base id: own id}),
    else any skill the game has (have), as Rien Yi Sang's 9-coin special. ValueError for a gap in the
    numbers, a copy of nothing, or an id the game has."""
    attrs = [a["skillId"] for a in lit(own_rec.get("attributeList"))]
    nums = sorted(int(n) for n in (skin.get("moves") or {}) if str(n).isdigit() and int(n) > len(attrs))
    if nums and nums != list(range(len(attrs) + 1, len(attrs) + 1 + len(nums))):
        raise ValueError(f"skills past its own {len(attrs)} must be numbered on from {len(attrs) + 1}: {nums}")
    if len(attrs) + len(nums) > 79:
        raise ValueError("too many skills of its own")
    out = []
    for n in nums:
        src = (skin["moves"][str(n)] or {}).get("copy", "1")
        if isinstance(src, int) and not isinstance(src, bool):
            own = (own_ids or {}).get(src, src if src in have else None)
            if own is None:
                raise ValueError(f"skill {n}: copy {src} is no skill the game has")
        elif str(src).isdigit() and 1 <= int(src) <= len(attrs):
            own = attrs[int(src) - 1]
        else:
            raise ValueError(f"skill {n}: copy names one of its first {len(attrs)} skills or a base skill's id")
        new = skin["identity"] * 100 + 20 + n
        if new in have:
            raise ValueError(f"skill {n}: id {new} is taken")
        out.append((n, own, new))
    return out


def deal(own_rec, moves):
    """A move's "dealt": n - that many of the skill in the identity's deck (the game's attributeList
    "number": 3, 2, 1 for S1-S3, 0 for a skill only a card turning brings), in place. A deck of
    one of each, as many as the unit has slots, puts every one of them in its hand every turn."""
    if not any(str(n).isdigit() and "dealt" in (m or {}) for n, m in moves.items()):
        return                                          # a unit that picks by its pattern may deal none
    attrs = lit(own_rec.get("attributeList"))
    for n, m in moves.items():
        if not (str(n).isdigit() and "dealt" in (m or {})):
            continue
        k = int(n)
        if not 1 <= k <= len(attrs) or not isinstance(m["dealt"], int) or not 0 <= m["dealt"] <= 9:
            raise ValueError(f"skill {n}: dealt is 0-9 copies of one of its skills")
        attrs[k - 1]["number"] = m["dealt"]
    if attrs and not any(a.get("number", 1) for a in attrs):
        raise ValueError("its deck holds no skill at all")
    own_rec["attributeList"] = attrs


def as_written(sid, skills, swaps):
    """Skill sid as this build has it: with the moves written onto it (swaps), else as it was. A boss
    that fights with an identity's skills copies these - not the starter kit they began as."""
    return swaps[sid] if sid in swaps else skills[sid]


def kit_identity(base_rec, boss, ids, dealt_only):
    """base_rec's skills as boss's own (ids: {old: new}), attacks and guards alike; dealt_only leaves
    out a skill only a card turning brings."""
    own = with_own_skills(base_rec, ids)
    return dict(base_rec, id=boss, defenseSkillIDList=list(own.get("defenseSkillIDList") or []),
                attributeList=[a for a in own["attributeList"] if a.get("number", 1) or not dealt_only])


def own_skill(rec, new, own_text=False):
    """Skill record `rec` as skill `new`, a copy: it shows the old skill's icon, and - unless it
    has words of its own - the old skill's text (the game's own "iconID" and "textID")."""
    out = dict(copy.deepcopy(rec), id=new)
    first = out["skillData"][0]
    first.setdefault("iconID", rec["id"])
    if own_text:
        out.pop("textID", None)
    else:
        out.setdefault("textID", rec["id"])
    return out


def with_own_skills(rec, ids):
    """Identity record fields naming skills, moved to its own skill ids ({old: new})."""
    return {"attributeList": [dict(a, skillId=ids.get(a["skillId"], a["skillId"])) for a in lit(rec.get("attributeList"))],
            "defenseSkillIDList": [ids.get(i, i) for i in lit(rec.get("defenseSkillIDList"))]}


def clone_record(kind, rec, base, new, folder=None, skill_ids=None):
    """A copy of `rec` as identity `new`'s, if it is identity `base`'s in table `kind`; else None.
    The card thumbnail points at an art folder the new id has none of its own of: `folder` (an
    identity whose card it shows), else the base's."""
    key = IDENTITY_KEYS.get(kind)
    if key is not None:
        if rec.get(key) != base:
            return None
        out = dict(copy.deepcopy(rec), **{key: new})
        if kind == "personality" and new // 100 != base // 100 and "characterId" in out:
            # an identity of one sinner's kit in another's slot: the game files an identity under
            # its record's sinner, the one its number names (<1 + sinner, 2 digits><nn>)
            out["characterId"] = new // 100 - 100
        if kind == "skin" and skill_ids and out.get("skillDataList"):     # which motion each skill plays: its own skills'
            moved = [dict(d, skillId=skill_ids.get(d.get("skillId"), d.get("skillId"))) for d in lit(out["skillDataList"])]
            out["skillDataList"] = str(moved) if isinstance(out["skillDataList"], str) else moved
        if kind == "personality-cg-thumbnail" and (folder or not out.get("folderName")):
            out["folderName"] = str(folder or base)
        return out
    if kind.startswith("illust-pivots-") and str(rec.get("id", "")).startswith(f"{base}_"):
        return dict(copy.deepcopy(rec), id=f"{new}_{rec['id'][len(str(base)) + 1:]}")
    return None


def add_clones(kind, records, clones, folders=None, skill_maps=None):
    """records plus a clone of each base record for every {new id: base id} in `clones`
    (folders: {new id: the identity whose card art it shows}, see clone_record)."""
    out = list(records)
    for new, base in sorted(clones.items()):
        folder = (folders or {}).get(new)
        if kind == "personality-cg-thumbnail" and folder:
            base = folder                           # the card it shows: that identity's record, whole
        out += [c for c in (clone_record(kind, r, base, new, folder, (skill_maps or {}).get(new)) for r in records)
                if c is not None]
    return out


def ally_base(pers, of):
    """The identity record an ally of identity `of` is a copy of: `of` itself when it has no
    battle script and no hidden skills (either would drive a body it no longer has), else the
    lowest such identity of the same sinner. ValueError when the sinner has none."""
    def clean(r):
        return not r.get("unitScriptID") and all(a.get("number", 1) for a in lit(r.get("attributeList")))
    if of in pers and clean(pers[of]):
        return of
    same = sorted(i for i, r in pers.items() if i // 100 == of // 100 and clean(r))
    if not same:
        raise ValueError(f"no identity of {of}'s sinner without a battle script of its own to copy")
    return same[0]


def check_new_ids(have, clones):
    """Refuse a new id the game already uses, or a base it doesn't have (ValueError)."""
    for new, base in clones.items():
        if new in have:
            raise ValueError(f"identity {new} already exists in this game version")
        if base not in have:
            raise ValueError(f"identity {base} (to clone {new} from) isn't in this game version")


def swap_passives(rec, battle, support):
    """A copy of a personality-passive record with these passive ids at every uptie level
    (passives are coded per id in the client: borrowed ones bring their own effect)."""
    out = copy.deepcopy(rec)
    for key, ids in (("battlePassiveList", battle), ("supporterPassiveList", support)):
        out[key] = [dict(lv, passiveIDList=list(ids)) for lv in rec.get(key, [])]
    return out


CLONE = "=clone"     # in a record's edits: this id is new, a copy of that record with the edits on it
DROP = "=drop"       # a field's value in a record's edits: the field removed
EVERY = "*"          # in a table's edits: these fields on every record of it that has them
APPEND = "+records"  # in a table's edits: whole records added as they are (a table with no ids: the story
                     # characters' scenario-asset), once, to the first of its files, skipped where the name is taken


def new_records(kind, records, edits):
    """The records a table's edits add: {new id: {"=clone": base id, field: value...}} -> copies
    of the base records under their new ids, edited. A table is kept in several files: a base
    that isn't among these records is another file's to copy. ValueError for an id the table
    already has."""
    by_id = {r.get("id"): r for r in records if isinstance(r, dict)}
    out = []
    for new, fields in sorted((k, v) for k, v in edits.items() if k != EVERY):
        if CLONE not in fields:
            continue
        base = fields[CLONE]
        if new in by_id:
            raise ValueError(f"{kind} {new} already exists in this game version")
        if base not in by_id:
            continue
        rec = dict(copy.deepcopy(by_id[base]), id=new)
        set_fields(rec, fields)
        out.append(rec)
    return out


FOCUS_UNIT, FOCUS_PART = 8603, 860301   # the game's own ordinary enemy made a focused encounter's target


def focus_id(enemy):
    """The id a fight's enemy goes by in a focused encounter: 98837 -> 88837. The game looks an id up
    among the enemies first, so the focused copy needs one of its own; the client patch reads it back
    (story::enemy_of), so everything a fight says about 98837 holds for both."""
    enemy = int(enemy)
    if not 98800 <= enemy <= 98999:
        raise ValueError(f"enemy {enemy}: a focused encounter's enemies are 98800-98999")
    return enemy - 10000


def focused(enemy, later=()):
    """An enemy record as a focused encounter's target: (its "abnormality-unit" edits, its body part's
    "abnormality-part" edits), as the game makes its own ordinary enemies one (isOriginNormalEnemy): the
    unit has the HP, skills and passives; its one part the speed, stagger and resistances. later: skills
    of the forms it takes in place - known to it, never drawn (number 0) until the client patch swaps them in."""
    rec = {k: lit(v) if isinstance(v, str) and v[:1] in "[{" and v else v for k, v in enemy.items()}
    new = focus_id(rec["id"])
    part = new * 100 + 1
    attrs = [dict(a) for a in rec.get("attributeList") or []]
    by_pattern = rec.get("patternID") == "PickByPattern_Enemy" and bool(rec.get("patternList"))
    if not by_pattern and not any(a.get("number", 1) > 0 for a in attrs):
        attrs = [dict(a, number=1) for a in attrs]
    have = {a["skillId"] for a in attrs}
    attrs += [{"skillId": i, "number": 0} for i in dict.fromkeys(later) if i not in have]
    mind = rec.get("hasMp", "mp" in rec) in (True, "true", "True")
    slots = rec.get("startActionSlotNumList") or [rec.get("startActionSlotNum", 1)]
    unit = {CLONE: FOCUS_UNIT, "isOriginNormalEnemy": True, "abnormalityPartList": [part],
            "nameID": rec.get("nameID", rec["id"]), "sdPortrait": rec.get("sdPortrait", rec["id"]),
            "patternID": "PickByPattern_Abnormality" if by_pattern else "AutoPickAllUnlocked",
            "patternList": rec["patternList"] if by_pattern else DROP,
            "startActionSlotNum": slots[0], "maxActionSlotNum": max(rec.get("maxActionSlotNum") or 1, slots[0]),
            "attributeList": attrs, "hasMp": mind, "passiveSet": rec.get("passiveSet") or {"passiveIdList": []}}
    for k in ("appearance", "hp"):
        unit[k] = rec[k]
    for k in ("unitKeywordList", "associationList", "level", "mp", "lowMorale", "panic", "panicType", "mentalConditionInfo",
              "defenseSkillIDList", "initBuffList", "unitScriptID"):
        unit[k] = rec.get(k, DROP)
    body = {CLONE: FOCUS_PART, "hp": rec["hp"], "defCorrection": rec.get("defCorrection", 0),
            "slotWeightConditionList": rec.get("slotWeightConditionList") or ["Default1"],
            "hasMp": False, "spreadMpEffectToAbnormality": "true" if mind else "false"}
    for k in ("minSpeedList", "maxSpeedList", "breakSection", "resistInfo"):
        body[k] = rec[k]
    return {new: unit}, {part: body}


BODY_LINK = "EmptyBody"     # the game's own mark: this skill is used by the body part


def body_linked(levels):
    """A skill's levels, usable by a focused encounter's one part (BODY): the game drops a skill that names no
    part (AddSkillToPart), so an ordinary enemy's skill needs its mark there. The first level holds it, and
    any later one with a list of its own."""
    for n, lv in enumerate(levels or []):
        if n and "abilityScriptList" not in lv:
            continue
        have = lv.get("abilityScriptList") or []
        if not any(a.get("scriptName") == BODY_LINK for a in have):
            lv["abilityScriptList"] = list(have) + [{"scriptName": BODY_LINK}]
    return levels


def focus_skills(units):
    """Every skill the focused units ("abnormality-unit" edits) use: dealt, held for a later form, or defending."""
    return {i for u in units.values() if u.get("isOriginNormalEnemy")
            for i in [a["skillId"] for a in u.get("attributeList") or []]
            + (u["defenseSkillIDList"] if isinstance(u.get("defenseSkillIDList"), list) else [])}


def coin_color(rec, color):
    """A skill record with every coin of every level drawn as `color` (the game's COIN_COLOR_TYPE:
    GOLD, GREY, GREEN - A Certain Sinclair's -, PURPLE - Muga Ryoshu's), its encoding kept."""
    out = copy.deepcopy(rec)
    levels = lit(out.get("skillData")) if out.get("skillData") else []
    for lv in levels:
        for coin in lv.get("coinList") or []:
            if isinstance(coin, dict):
                coin["color"] = color
    if levels:
        out["skillData"] = str(levels) if isinstance(out.get("skillData"), str) else levels
    return out


def set_fields(record, fields):
    """record's fields set from fields, keeping each one's own encoding (some are stored as
    Python-literal strings); "+passives": [ids] joins the unit's passiveSet.passiveIdList;
    "a.b": value sets b inside the record's a, the rest of a as it is (ValueError when the record
    has no such a to set it in); a field set to DROP is removed."""
    for k, v in fields.items():
        if k == CLONE:
            continue
        if v == DROP:                               # the field taken out (a copy without its base's battle script)
            record.pop(k, None)
            continue
        if "." in k:
            head, tail = k.split(".", 1)
            inner = lit(record.get(head)) if record.get(head) else None
            if not isinstance(inner, dict) or "." in tail:
                raise ValueError(f"{k}: the record has no {head} to set {tail} in")
            inner = dict(inner, **{tail: v})
            record[head] = str(inner) if isinstance(record.get(head), str) else inner
            continue
        if k == "+passives":
            ps = lit(record.get("passiveSet")) if record.get("passiveSet") else {}
            ps = dict(ps, passiveIdList=list(ps.get("passiveIdList", [])) + [i for i in v if i not in ps.get("passiveIdList", [])])
            record["passiveSet"] = str(ps) if isinstance(record.get("passiveSet"), str) else ps
            continue
        record[k] = str(v) if isinstance(record.get(k), str) and not isinstance(v, str) else v


def rewrite_static(static_path, swaps, skill_swaps=None, clones=None, passive_swaps=None, stat_edits=None,
                   folders=None, record_edits=None, skill_maps=None, broken=None, spare=(), black=(), level=None):
    """Rewrite identity records (and skill records) in the static-data bundle.
    swaps = {identity id: helper record}; skill_swaps = {skill id: new record};
    clones = {new identity id: base id}: cloned after the swaps, so a clone wears the base's, and
    then a clone's own swaps, passives and stats go on it (a boss form of its own);
    passive_swaps = {identity id: {"battle": [passive ids], "support": [passive ids]}};
    stat_edits = {identity id: {"hp": base HP, "speed": [min, max]}} (edit_stats);
    folders = {new identity id: identity whose card art it shows} (clone_record);
    record_edits = {table: {record id: {field: value}}}: fields set on any table's records (a
    fight's stage and enemies); "+passives" adds passive ids to a unit's passiveSet; "=clone":
    base id makes the record a new one, a copy of that one (new_records); a new skill named in
    skill_swaps is that record instead;
    skill_maps = {new identity id: {base skill id: its own skill id}}: its skin record names its
    own skills (clone_record);
    broken = BROKEN-shaped numbers (or None: off): every identity changed here, and its own skills,
    made overwhelming (break_records), after everything else - but the identities in spare (a skin
    that says "broken": false: as its mod made it).
    level = a dict {"ids": the identities whose skills are held to LEVELS (level_kits)}; "texts": skills
    with words of our own}; it gets "copies": {new skill id: the skill it is an evened copy of}.
    Returns (bundle bytes, [identity ids changed], [skill ids changed])."""
    UnityPy = unitypy()
    env = UnityPy.load(static_path)
    skill_swaps = skill_swaps or {}
    clones = clones or {}
    passive_swaps = passive_swaps or {}
    stat_edits = stat_edits or {}
    record_edits = record_edits or {}
    linked = focus_skills(record_edits.get("abnormality-unit", {}))
    done, done_skills = set(), set()
    added = set()                                   # (table, new id): the records "=clone" made
    appended = set()                                # tables whole records were added to (APPEND)
    pending, loaded = {}, []                        # tables to write back; tables the broken pass reads
    broken_count[:] = [0, 0]

    def edit(kind, doc, i, x):
        """Apply this record's edits in place; True when anything changed."""
        every = record_edits.get(kind, {}).get(EVERY)
        if every:                                   # a rule over the whole table: fields the record has
            every = {k: v for k, v in every.items() if isinstance(lit(x.get(k.split(".")[0]) or None), dict) or "." not in k}
            set_fields(x, every)
        mine = record_edits.get(kind, {}).get(x.get("id", x.get(IDENTITY_KEYS.get(kind, "id"))))
        if mine:                                    # its own fields first; its swaps and stats still go on
            set_fields(x, mine)
        return of_kind(kind, doc, i, x) or bool(mine) or bool(every)

    def of_kind(kind, doc, i, x):
        if kind == "personality":
            h = swaps.get(x.get("id"))
            hit = False
            if x.get("id") in stat_edits:
                edit_stats(x, stat_edits[x["id"]])
                done.add(x["id"])
                hit = True
            if not h:
                return hit
            # a helper's skills come once each; a boss form's as dealt in its moveset (_numbers)
            new = {"appearance": h["appearance"],
                   "attributeList": [{"skillId": a["skillId"], "number": a.get("number", 1) if h.get("_numbers") else 1}
                                     for a in lit(h.get("attributeList"))],
                   "defenseSkillIDList": list(lit(h.get("defenseSkillIDList")))}
            if h.get("_script") and h.get("unitScriptID"):
                # the helper's own battle script too: the identity's would drive a body it no
                # longer has (Wild Hunt's mount)
                new["unitScriptID"] = h["unitScriptID"]
            for k, v in new.items():
                # keep the record's own encoding: some fields are stored as Python-literal strings
                x[k] = str(v) if isinstance(x.get(k), str) and not isinstance(v, str) else v
            done.add(x["id"])
            return True
        if kind == "skill":
            if x.get("id") not in skill_swaps:
                return False
            doc["list"][i] = skill_swaps[x["id"]]
            done_skills.add(x["id"])
            return True
        if kind == "personality-passive":
            sw = passive_swaps.get(x.get("personalityID"))
            if not sw:
                return False
            doc["list"][i] = swap_passives(x, sw.get("battle", []), sw.get("support", []))
            return True
        return False                                # a table here only for its clones

    for path, obj in env.container.items():
        if obj.type.name != "TextAsset":
            continue
        kind = path.split("/static-data/")[1].split("/")[0] if "/static-data/" in path else ""
        is_pers = kind == "personality"
        cloned = bool(clones) and (kind in IDENTITY_KEYS or kind.startswith("illust-pivots-"))
        keep = (bool(broken or level) and kind in ("personality", "skin", "skill")) or (bool(black or linked) and kind == "skill")
        if not (is_pers or cloned or (skill_swaps and kind == "skill") or kind in record_edits
                or (passive_swaps and kind == "personality-passive") or keep):
            continue
        doc = _text(obj)
        hit = False
        for i, x in enumerate(doc.get("list", [])):
            hit = edit(kind, doc, i, x) or hit
        extra = record_edits.get(kind, {}).get(APPEND)
        if extra and kind not in appended:          # a table kept in several files: added to one of them only
            names = {r.get("name") for r in doc.get("list", []) if isinstance(r, dict)}
            fresh = [copy.deepcopy(r) for r in extra if r.get("name") not in names]
            if fresh:
                doc["list"] = list(doc.get("list", [])) + fresh
                hit = True
            appended.add(kind)
        more = new_records(kind, doc.get("list", []), {k: v for k, v in record_edits.get(kind, {}).items() if k != APPEND})
        if more:
            if kind == "skill":                     # a skill of our own, as built (its moves, its icon)
                more = [skill_swaps.get(r["id"], r) for r in more]
                done_skills.update(r["id"] for r in more if r["id"] in skill_swaps)
            doc["list"] = list(doc.get("list", [])) + more
            added.update((kind, r["id"]) for r in more)
            hit = True
        if cloned:
            old = len(doc.get("list", []))
            grown = add_clones(kind, doc.get("list", []), clones, folders, skill_maps)
            if len(grown) != old:
                doc["list"] = grown
                hit = True
                done.update(n for n in clones if is_pers and any(r.get("id") == n for r in grown))
                for i in range(old, len(grown)):    # a clone's own edits, on top of the base's
                    edit(kind, doc, i, grown[i])
        if keep:
            loaded.append((kind, obj, doc))
        if hit:
            pending[id(obj)] = (obj, doc)
    if broken:
        lists = {}
        for kind, obj, doc in loaded:
            lists.setdefault(kind, []).extend(doc.get("list", []))
        ours = {i for k, i in added if k == "skill"}   # new ids only: a stock skill edited in place is other units' too
        ids, skills = break_records(lists, (set(done) | set(clones)) - set(spare), ours, broken)
        for kind, obj, doc in loaded:
            mine = {"personality": set(ids), "skill": set(skills)}.get(kind, set())
            if any(r.get("id") in mine for r in doc.get("list", [])):
                pending[id(obj)] = (obj, doc)
        broken_count[:] = [len(ids), len(skills)]
    if level:
        lists = {}
        for kind, obj, doc in loaded:
            lists.setdefault(kind, []).extend(doc.get("list", []))
        made, level["copies"] = level_kits(lists, set(level["ids"]), {i for k, i in added if k == "skill"},
                                           level.get("texts", ()))
        owners = {i // 100 for i in level["copies"]}
        fresh = made
        for kind, obj, doc in loaded:
            if kind == "skill" and (fresh or any(r.get("id") in level["copies"] for r in doc.get("list", []))):
                doc["list"], fresh = list(doc.get("list", [])) + fresh, []
                pending[id(obj)] = (obj, doc)
            elif any(r.get(IDENTITY_KEYS.get(kind, "id")) in owners for r in doc.get("list", [])):
                pending[id(obj)] = (obj, doc)
        level["copies"] = {n: o for n, o in level["copies"].items() if n != o}
        black = set(black) | {n for n, o in level["copies"].items() if o in black}
    if black:                                        # black coins: every coin of these skills at BLACK_GRADE
        for kind, obj, doc in loaded:
            if kind != "skill":
                continue
            hit = False
            for rec in doc.get("list", []):
                if rec.get("id") in black:
                    _put(rec, "skillData", black_coins)
                    hit = True
            if hit:
                pending[id(obj)] = (obj, doc)
    for kind, obj, doc in loaded if linked else ():
        mine = [r for r in doc.get("list", []) if r.get("id") in linked] if kind == "skill" else []
        for rec in mine:
            _put(rec, "skillData", body_linked)
        if mine:
            pending[id(obj)] = (obj, doc)
    for obj, doc in pending.values():                # each changed table written once, at the end
        ta = obj.read()
        ta.m_Script = json.dumps(doc, ensure_ascii=False, separators=(",", ":"))
        ta.save()
    for kind, recs in sorted(record_edits.items()):
        for new, fields in sorted((k, v) for k, v in recs.items() if k not in (EVERY, APPEND)):
            if CLONE in fields and (kind, new) not in added:
                raise ValueError(f"{kind} {fields[CLONE]} (to copy {new} from) isn't in this game version")
    return env.file.save(packer="none"), sorted(done), sorted(done_skills)
