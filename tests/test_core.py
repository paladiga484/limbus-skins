"""Core pieces that decide what the game reads: bundles, CRCs, sessions, selection."""
import copy
import glob
import contextlib
import io
import json
import math
import os

os.environ["LIMBUS_SKINS_LOCAL"] = ""           # the machine's own local skins stay out of the tests
import re
import socket
import struct
import sys
import tempfile
import unittest
import zlib
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from limbus_skins import art, bundle, cli, mods, paths, repaint, spine  # noqa: E402

os.environ.pop("LIMBUS_SKINS_PATCHLC", None)        # as players have it, whoever runs the tests (patchlc sets it)

HDR = {"ver": 8, "uver": "5.x.x", "urev": "6000.3.12f1", "flags": 0}


def fake_bundle(payload=b"\x01" * 300 + b"\x02" * 200):
    nodes = [[0, 300, 4, "CAB-test"], [300, 200, 0, "CAB-test.resS"]]
    return bundle.build(HDR, nodes, payload)


class Bundles(unittest.TestCase):
    def test_round_trip(self):
        raw = fake_bundle()
        hdr, blocks, nodes, data = bundle.parse(raw)
        self.assertEqual([n[3] for n in nodes], ["CAB-test", "CAB-test.resS"])
        self.assertEqual(bundle.crc(raw), zlib.crc32(data) & 0xFFFFFFFF)

    def test_lz4_blocks_are_read(self):
        import lz4.block
        payload = b"limbus" * 100
        comp = lz4.block.compress(payload, store_size=False)
        info = bytearray(16) + struct.pack(">i", 1) + struct.pack(">IIH", len(payload), len(comp), 2)
        info += struct.pack(">i", 1) + struct.pack(">qqI", 0, len(payload), 4) + b"CAB-x\0"
        head = b"UnityFS\0" + struct.pack(">I", 6) + b"5.x.x\0" + b"2019\0"
        raw = head + struct.pack(">qIII", 0, len(info), len(info), 0) + bytes(info) + comp
        self.assertEqual(bundle.parse(raw)[3], payload)

    def test_forge_hits_any_target_and_keeps_content(self):
        raw = fake_bundle()
        for target in (0, 0xDEADBEEF, bundle.crc(fake_bundle(b"\x07" * 500))):
            out = bundle.forge(raw, target)
            self.assertEqual(bundle.crc(out), target)
            _, _, nodes, data = bundle.parse(out)
            self.assertEqual(data[:300], b"\x01" * 300)         # serialized file intact, 4 bytes after it
            self.assertEqual(nodes[0][1], 304)
            self.assertEqual(data[nodes[1][0]:nodes[1][0] + 200], b"\x02" * 200)

    def test_not_a_bundle(self):
        with self.assertRaises(ValueError):
            bundle.parse(b"PNG....")


class SteamRoots(unittest.TestCase):
    def test_the_steam_the_launcher_found_comes_first(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"STEAM_ROOT": tmp}):
            self.assertEqual(paths.steam_roots()[0], tmp)
        with mock.patch.dict(os.environ, {"STEAM_ROOT": "/nowhere/at/all"}):
            self.assertNotIn("/nowhere/at/all", paths.steam_roots())


class Sessions(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cache = os.path.join(self.tmp.name, "cache")
        self.data = os.path.join(self.tmp.name, "data")
        for rel, body in (("aa/11/__data", b"stock-a"), ("aa/11/__info", b"info-a"), ("bb/22/__data", b"stock-b")):
            os.makedirs(os.path.join(self.cache, os.path.dirname(rel)), exist_ok=True)
            with open(os.path.join(self.cache, rel), "wb") as f:
                f.write(body)
        self.p = mock.patch.object(mods, "game_running", return_value=False)
        self.p.start()

    def tearDown(self):
        self.p.stop()
        self.tmp.cleanup()

    def mod(self, name, files):
        root = os.path.join(self.tmp.name, "built", name, "files")
        for rel, body in files.items():
            os.makedirs(os.path.join(root, os.path.dirname(rel)), exist_ok=True)
            with open(os.path.join(root, rel), "wb") as f:
                f.write(body)
        return name, root

    def read(self, rel, root=None):
        with open(os.path.join(root or self.cache, rel), "rb") as f:
            return f.read()

    def client(self, name="client"):
        d = os.path.join(self.tmp.name, "pkg", name)
        os.makedirs(d, exist_ok=True)
        return d

    def stock(self):
        return (self.read("aa/11/__data"), self.read("aa/11/__info"), self.read("bb/22/__data"))

    def test_a_session_never_writes_the_games_own_files(self):
        s, c = mods.Session(self.cache, self.data), self.client()
        done = s.apply([self.mod("one", {"aa/11/__data": b"MOD", "aa/11/__info": b"MODINFO"})], [c], log=lambda *a: None)
        self.assertEqual(done, ["one"])
        self.assertEqual(self.stock(), (b"stock-a", b"info-a", b"stock-b"))      # an official session sees these
        self.assertEqual(self.read("aa/11/__data", os.path.join(c, mods.MODCACHE)), b"MOD")   # the patch reads this
        self.assertFalse(os.path.exists(os.path.join(c, mods.MODCACHE, "aa/11/__info")))   # bundles alone
        self.assertEqual(s.current()["mods"], ["one"])
        s.restore(log=lambda *a: None)
        self.assertFalse(os.path.exists(os.path.join(c, mods.MODCACHE)))
        self.assertIsNone(s.current())
        self.assertEqual(self.stock(), (b"stock-a", b"info-a", b"stock-b"))

    def test_a_watch_ends_its_own_session(self):
        s, c, quiet = mods.Session(self.cache, self.data), self.client(), (lambda *a: None)
        s.apply([self.mod("one", {"aa/11/__data": b"ONE"})], [c], log=quiet)
        playing = iter([True, False])
        with mock.patch.object(mods, "game_running", side_effect=lambda: next(playing, False)), \
                mock.patch.object(mods.time, "sleep"):
            s.watch(log=quiet)
        self.assertFalse(os.path.exists(os.path.join(c, mods.MODCACHE)))
        self.assertIsNone(s.current())

    def test_a_game_started_again_at_once_keeps_its_skins(self):
        # closed and reopened within seconds: the first session's watch wakes after the second
        # session's skins went in, and must leave them for the second game
        s, c, quiet = mods.Session(self.cache, self.data), self.client(), (lambda *a: None)
        s.apply([self.mod("one", {"aa/11/__data": b"ONE"})], [c], log=quiet)
        playing = iter([True, False])

        def next_session(_):
            s.apply([self.mod("two", {"aa/11/__data": b"TWO"})], [c], log=quiet)
        with mock.patch.object(mods, "game_running", side_effect=lambda: next(playing, False)), \
                mock.patch.object(mods.time, "sleep", side_effect=next_session):
            s.watch(log=quiet)
        self.assertEqual(self.read("aa/11/__data", os.path.join(c, mods.MODCACHE)), b"TWO")
        self.assertEqual(s.current()["mods"], ["two"])

    def test_a_watch_whose_game_never_came_leaves_a_later_session_alone(self):
        s, c, quiet = mods.Session(self.cache, self.data), self.client(), (lambda *a: None)
        s.apply([self.mod("one", {"aa/11/__data": b"ONE"})], [c], log=quiet)

        def next_session(_):
            s.apply([self.mod("two", {"aa/11/__data": b"TWO"})], [c], log=quiet)
        with mock.patch.object(mods.time, "time", side_effect=[0, 0, 601]), \
                mock.patch.object(mods.time, "sleep", side_effect=next_session):
            s.watch(log=quiet)
        self.assertEqual(self.read("aa/11/__data", os.path.join(c, mods.MODCACHE)), b"TWO")
        self.assertEqual(s.current()["mods"], ["two"])

    def test_a_session_that_ends_badly_leaves_the_official_game_stock(self):
        # the window closed, the PC rebooted: nothing ran restore - and nothing needs to have
        s, c = mods.Session(self.cache, self.data), self.client()
        s.apply([self.mod("a", {"aa/11/__data": b"A"}), self.mod("b", {"bb/22/__data": b"B"})], [c], log=lambda *a: None)
        self.assertEqual(self.stock(), (b"stock-a", b"info-a", b"stock-b"))
        self.assertTrue(os.path.samefile(os.path.join(c, mods.MODCACHE, "aa", "11", "__data"),
                                         os.path.join(self.tmp.name, "built", "a", "files", "aa", "11", "__data")))

    def test_an_older_limbus_skins_swap_is_healed(self):
        # what 1.5 and before left after a bad end: the skin in the cache, the original in stock/
        with open(os.path.join(self.cache, "aa/11/__data"), "wb") as f:
            f.write(b"LEAKED")
        with open(os.path.join(self.cache, "bb/22/__data"), "wb") as f:
            f.write(b"LEAKED-NO-ORIGINAL")
        os.makedirs(os.path.join(self.data, "stock", "aa", "11"))
        with open(os.path.join(self.data, "stock", "aa", "11", "__data"), "wb") as f:
            f.write(b"stock-a")
        os.makedirs(os.path.join(self.cache, "cc", "33"))
        with open(os.path.join(self.cache, "cc", "33", "__extra"), "wb") as f:
            f.write(b"new")
        with open(os.path.join(self.data, "active.json"), "w") as f:
            json.dump({"files": [{"rel": "aa/11/__data", "new": False}, {"rel": "bb/22/__data", "new": False},
                                 {"rel": "cc/33/__extra", "new": True}, {"rel": "../../escape", "new": True}],
                       "mods": ["x"]}, f)
        s, logged = mods.Session(self.cache, self.data), []
        with mock.patch.object(mods, "game_running", return_value=True):
            with self.assertRaises(mods.ModError):              # not while the game has them open
                s.heal(log=logged.append)
        self.assertEqual(s.heal(log=logged.append), 3)
        self.assertEqual(self.read("aa/11/__data"), b"stock-a")             # its original back
        self.assertFalse(os.path.exists(os.path.join(self.cache, "bb", "22")))   # no original: the game re-downloads it
        self.assertFalse(os.path.exists(os.path.join(self.cache, "cc", "33", "__extra")))
        self.assertIsNone(s.active())
        self.assertFalse(os.path.exists(os.path.join(self.data, "stock")))
        self.assertTrue(any("1 the game downloads again" in line for line in logged), logged)
        self.assertEqual(s.heal(), 0)                                        # once is enough

    def test_greencliff_stays_green_when_vergilius_wildhunt_holds_wild_hunt(self):
        # a friend's `on all` (limbus-skins 1.3.2): vergilius-wildhunt and Greencliff's green Wild Hunt
        # both change Wild Hunt's file. Only that part may be skipped - Greencliff's own body goes in.
        s, c, logged = mods.Session(self.cache, self.data), self.client(), []
        done = s.apply([self.mod("vergilius-wildhunt", {"bb/22/__data": b"VERG"}),
                        self.mod("greencliff", {"aa/11/__data": b"GREEN"}),
                        self.mod("greencliff.forms", {"bb/22/__data": b"GREENHUNT"})], [c], log=logged.append)
        self.assertEqual(done, ["vergilius-wildhunt", "greencliff"])
        mc = os.path.join(c, mods.MODCACHE)
        self.assertEqual((self.read("aa/11/__data", mc), self.read("bb/22/__data", mc)), (b"GREEN", b"VERG"))
        self.assertTrue(any("skipped greencliff.forms" in line for line in logged))

    def test_skips_mods_for_bundles_the_game_replaced(self):
        s, c = mods.Session(self.cache, self.data), self.client()
        done = s.apply([self.mod("old", {"zz/99/__data": b"MOD"})], [c], log=lambda *a: None)
        self.assertEqual(done, [])
        self.assertFalse(os.path.exists(os.path.join(c, mods.MODCACHE, "zz")))

    def test_every_client_folder_gets_the_session_and_a_new_one_replaces_it(self):
        s, c, j = mods.Session(self.cache, self.data), self.client(), self.client("join")
        s.apply([self.mod("a", {"aa/11/__data": b"A"})], [c, j], log=lambda *a: None)
        s.apply([self.mod("b", {"bb/22/__data": b"B"})], [c], log=lambda *a: None)
        self.assertFalse(os.path.exists(os.path.join(j, mods.MODCACHE)))            # the last session's cleared
        self.assertFalse(os.path.exists(os.path.join(c, mods.MODCACHE, "aa")))
        self.assertEqual(self.read("bb/22/__data", os.path.join(c, mods.MODCACHE)), b"B")
        self.assertEqual(self.stock(), (b"stock-a", b"info-a", b"stock-b"))

    def test_refuses_while_the_game_runs(self):
        s, c = mods.Session(self.cache, self.data), self.client()
        s.apply([self.mod("a", {"aa/11/__data": b"A"})], [c], log=lambda *a: None)
        with mock.patch.object(mods, "game_running", return_value=True):
            with self.assertRaises(mods.ModError):
                s.restore(log=lambda *a: None)
            with self.assertRaises(mods.ModError):
                s.apply([], [c], log=lambda *a: None)
        self.assertEqual(self.read("aa/11/__data", os.path.join(c, mods.MODCACHE)), b"A")

    def test_sync_tree_keeps_only_whats_wanted_and_stays_inside(self):
        root, src = os.path.join(self.tmp.name, "tree"), os.path.join(self.tmp.name, "src")
        with open(src, "wb") as f:
            f.write(b"S")
        os.makedirs(os.path.join(root, "old", "x"))
        with open(os.path.join(root, "old", "x", "__data"), "wb") as f:
            f.write(b"O")
        mods.sync_tree(root, {"new/y/__data": src})
        self.assertEqual(sorted(os.listdir(root)), ["new"])
        with self.assertRaises(mods.ModError):
            mods.sync_tree(root, {"../outside": src})


class Selection(unittest.TestCase):
    SK = {"ahab": {"identity": 10808, "kind": "repaint", "tested": True, "becomes": "Ahab"},
          "kira": {"identity": 10814, "kind": "helper", "tested": False, "becomes": "Kira"},
          "rien": {"identity": 10115, "kind": "repaint", "tested": False, "becomes": "Rien"}}

    def test_kind_selectors(self):
        skins = {"a": {"identity": 10101, "kind": "helper"}, "b": {"identity": 10102, "kind": "repaint"}}
        self.assertEqual(cli.select(["repaints"], skins), ["b"])
        self.assertEqual(cli.select(["helpers"], skins), ["a"])

    def test_words(self):
        self.assertEqual(cli.select(["ahab"], self.SK), ["ahab"])
        self.assertEqual(cli.select(["10115"], self.SK), ["rien"])
        self.assertEqual(sorted(cli.select(["Ishmael"], self.SK)), ["ahab", "kira"])
        self.assertEqual(cli.select(["Yi-Sang"], self.SK), ["rien"])
        sk = dict(self.SK, ara={"identity": 10401, "kind": "helper", "tested": True, "becomes": "x"})
        for w in ("ryoshu", "Ryōshū", "RYŌSHŪ"):
            self.assertEqual(cli.select([w], sk), ["ara"])
        self.assertEqual(cli.select(["tested"], self.SK), ["ahab"])
        self.assertEqual(sorted(cli.select(["all"], self.SK)), ["ahab", "kira", "rien"])
        with self.assertRaises(SystemExit):
            cli.select(["nobody"], self.SK)


class OneCopy(unittest.TestCase):
    # friend, 2026-11-05: "remove dupes" - a reskin and its own identity, or two reskins in one
    # body, put the same character in the game twice; one copy of a character is on at a time
    SK = {"starbuck": {"identity": 10107, "kind": "repaint", "dupe_of": "starbuck-id"},
          "starbuck-id": {"identity": 10196, "kind": "identity"},
          "jun-gregor": {"identity": 11208, "kind": "repaint", "dupe_of": "jun-gregor-id"},
          "jun-gregor-id": {"identity": 11296, "kind": "identity", "dupe_of": "jun-ishmael-id"},
          "jun-ishmael": {"identity": 10811, "kind": "repaint", "dupe_of": "jun-ishmael-id"},
          "jun-ishmael-id": {"identity": 10893, "kind": "identity"},
          "ahab": {"identity": 10808, "kind": "repaint"}}

    def test_the_catalog_knows_each_characters_copies(self):
        from limbus_skins.build import catalog, character
        sk = catalog()
        self.assertEqual(sk["starbuck"]["dupe_of"], "starbuck-id")              # its own identity stands for it
        self.assertEqual(sk["queen-of-hatred"]["dupe_of"], "queen-of-hatred-id")
        self.assertEqual(sk["dulcinea"]["dupe_of"], "dulcinea-id")
        self.assertEqual(sk["vergilius-id"]["dupe_of"], "vergilius")            # a copy of what 10710 wears
        self.assertEqual(sk["kali-id"]["dupe_of"], "kali")
        self.assertEqual({character(sk, k) for k in ("jun-ishmael", "jun-ishmael-id", "jun-gregor", "jun-gregor-id")},
                         {"jun-ishmael-id"})                                    # four Juns, one body
        for k in ("vergilius-boss-id", "distorted-kim-id", "butterfly-yisang", "roland", "matthias"):
            self.assertEqual(character(sk, k), k)                               # a body of their own
        bodies = {}
        for k, s in sk.items():                                # no two characters left in one body
            body = s.get("source") or s.get("helper")
            if body and character(sk, k) == k:
                self.assertNotIn(body, bodies, (k, bodies.get(body)))
                bodies[body] = k

    def test_every_identity_of_our_own_has_an_id_no_other_has(self):
        from limbus_skins.build import catalog
        seen = {}
        for k, s in sorted(catalog().items()):
            if s["kind"] == "identity":
                self.assertNotIn(s["identity"], seen, f"{k} and {seen.get(s['identity'])} share {s['identity']}")
                seen[s["identity"]] = k

    def test_a_name_is_a_characters_name_and_a_title_reads_like_the_games(self):
        # friend, 2026-11-14: "fix the naming of the ids cuz most of them are broken" - the game shows
        # an identity's title (two short lines, "The Pequod\nFirst Mate") and then the name ("Yi Sang")
        from limbus_skins.build import NAME_KINDS, catalog, display_name
        for k, s in sorted(catalog().items()):
            if s["kind"] in NAME_KINDS or s["kind"] == "identity":
                n = display_name(s, k)
                self.assertTrue(0 < len(n) <= 20, f"{k}: {n!r}")
                self.assertNotRegex(n, r", the |\bin (his|her|their)\b|\bbody\b|looks only", f"{k}: {n!r}")
            t = s.get("game_title")
            if t is not None:
                lines = t.split("\n")
                self.assertTrue(1 <= len(lines) <= 3 and all(0 < len(x) <= 29 for x in lines), f"{k}: {t!r}")

    def test_a_copy_must_name_a_skin_and_never_loop(self):
        from limbus_skins.build import check_copies
        check_copies(self.SK)
        with self.assertRaises(ValueError):
            check_copies(dict(self.SK, ahab={"identity": 10808, "kind": "repaint", "dupe_of": "nobody"}))
        with self.assertRaises(ValueError):
            check_copies(dict(self.SK, **{"starbuck-id": {"identity": 10196, "kind": "identity", "dupe_of": "starbuck"}}))

    def test_two_identities_never_share_a_number(self):
        from limbus_skins.build import check_copies
        with self.assertRaisesRegex(ValueError, "both identity 10190"):
            check_copies({"one": {"identity": 10190, "kind": "identity"}, "two": {"identity": 10190, "kind": "identity"}})

    def test_all_turns_on_one_copy_of_each_character(self):
        self.assertEqual(cli.one_each(list(self.SK), self.SK), ["starbuck-id", "jun-ishmael-id", "ahab"])
        self.assertEqual(cli.one_each(["jun-gregor", "jun-ishmael"], self.SK), ["jun-ishmael"])  # the newest
        self.assertEqual(cli.one_each(["starbuck"], self.SK), ["starbuck"])

    def test_an_older_state_with_both_copies_keeps_the_characters_own_identity(self):
        on = ["starbuck", "starbuck-id", "jun-gregor", "jun-ishmael", "ahab"]
        self.assertEqual(cli.dedupe(on, self.SK), (["starbuck-id", "jun-ishmael", "ahab"], ["starbuck", "jun-gregor"]))
        self.assertEqual(cli.dedupe(["ahab", "starbuck"], self.SK), (["ahab", "starbuck"], []))

    def test_the_commands_keep_one_copy_on(self):
        from limbus_skins.build import catalog, character
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(
                os.environ, {"XDG_CONFIG_HOME": home, "XDG_DATA_HOME": home, "APPDATA": home, "LOCALAPPDATA": home,
                             "LIMBUS_SKINS_PATCHLC": ""}), mock.patch("sys.stdout"), mock.patch("sys.stderr"):
            state = os.path.join(home, "limbus-skins", "state.json")

            def on():
                with open(state) as f:
                    return json.load(f)["on"]
            self.assertEqual(cli.main(["on", "starbuck-id"]), 0)
            self.assertEqual(cli.main(["on", "starbuck"]), 0)
            self.assertEqual(on(), ["starbuck"])                                 # the newest choice wins
            self.assertEqual(cli.main(["on", "all"]), 0)
            sk, now = catalog(), on()
            self.assertIn("starbuck-id", now)
            self.assertNotIn("starbuck", now)
            self.assertEqual(len({character(sk, k) for k in now}), len(now))     # no character twice
            self.assertIn("binah-id", now)                                       # a whole identity of its own stands
            self.assertNotIn("binah", now)                                       # for its character: Rodion stays Rodion
            self.assertLessEqual({"twilight", "nothing-there", "whitenight"}, set(now))   # fights share no identity
            self.assertEqual(cli.main(["on", "twilight"]), 0)                    # one fight on keeps the others
            self.assertLessEqual({"twilight", "nothing-there", "whitenight"}, set(on()))
            with open(state, "w") as f:                                          # as an older limbus-skins left it
                json.dump({"on": ["sora", "sora-id", "ahab"]}, f)
            self.assertEqual(cli.main(["list"]), 0)
            self.assertEqual(on(), ["sora-id", "ahab"])

    @mock.patch("limbus_skins.build.lacking", return_value={})      # every mod here
    def test_list_json_is_what_an_app_reads(self, _):
        import io
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(
                os.environ, {"XDG_CONFIG_HOME": home, "XDG_DATA_HOME": home, "APPDATA": home, "LOCALAPPDATA": home,
                             "LIMBUS_SKINS_PATCHLC": ""}), mock.patch("sys.stderr"):
            with mock.patch("sys.stdout"):
                self.assertEqual(cli.main(["on", "ahab"]), 0)
            out = io.StringIO()
            with mock.patch("sys.stdout", out):
                self.assertEqual(cli.main(["list", "--json"]), 0)
            rows = json.loads(out.getvalue())
            ahab = next(r for r in rows if r["key"] == "ahab")
            self.assertTrue(ahab["on"])
            self.assertEqual(sum(r["on"] for r in rows), 1)
            self.assertEqual(set(ahab), {"key", "sinner", "identity", "kind", "becomes", "on", "tested", "boss", "mod"})
            self.assertIsNone(ahab["mod"])
            # a mod that is an identity of its own now: patchlc stops offering it over its sinner's body
            self.assertEqual(next(r for r in rows if r["key"] == "nursefather-kira")["mod"], "Middle_NurseFather_Kira")
            self.assertTrue(all(isinstance(r["sinner"], str) and r["sinner"] for r in rows))


def fake_catalog(entries, mislabel=()):
    """An Addressables catalog.bin as the game's lays out a bundle: its 16-byte hash, its folder name
    (u32 length 32, then the name), and the record [where the hash is][where the name is][CRC][size].
    mislabel: hashes whose record points at another folder's name."""
    blob = bytearray(64)
    for folder, h, size in entries:
        blob += f"sd_x_assets_all_{h}.bundle".encode()
        x = len(blob)
        blob += bytes.fromhex(h)
        blob += struct.pack("<I", 32)
        n = len(blob)
        blob += (("f" * 32) if h in mislabel else folder).encode() + b"\x00\x00"
        blob += struct.pack("<IIII", x, n, 0xBC5EE30D, size)
    return bytes(blob)


class CacheLeftovers(unittest.TestCase):
    # friend, 2026-11-05: "i need it to not leak" - a modded bundle swapped in with no record of it
    # stays in the game's own cache, and its stock CRC hides it from the game. Every cached bundle
    # is held against the size the game's own catalog says it ships with.
    A, B, C, D = ("a" * 32, "1" * 32), ("b" * 32, "2" * 32), ("c" * 32, "3" * 32), ("d" * 32, "4" * 32)

    def setUp(self):                                # whether or not the real game happens to be on
        p = mock.patch.object(mods, "game_running", return_value=False)
        p.start()
        self.addCleanup(p.stop)

    def cache(self, root, sizes):
        c = os.path.join(root, "LocalLow", "Unity", "ProjectMoon_LimbusCompany")
        for (folder, h), n in sizes.items():
            os.makedirs(os.path.join(c, folder, h))
            with open(os.path.join(c, folder, h, "__data"), "wb") as f:
                f.write(b"U" * n)
        return c

    def put_catalog(self, root, blob):
        d = os.path.join(root, "LocalLow", "ProjectMoon", "LimbusCompany", "com.unity.addressables")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "catalog_S1.bin"), "wb") as f:
            f.write(blob)

    def test_the_catalog_gives_each_bundle_its_stock_size(self):
        from limbus_skins import game
        cat = fake_catalog([(*self.A, 100), (*self.B, 200)], mislabel={self.B[1]})
        self.assertEqual(game.stock_size(cat, *self.A), 100)
        self.assertIsNone(game.stock_size(cat, *self.B))       # its record names another folder: not taken
        self.assertIsNone(game.stock_size(cat, *self.C))       # not in the catalog

    def test_a_bundle_that_isnt_its_stock_size_is_a_leftover(self):
        from limbus_skins import game
        with tempfile.TemporaryDirectory() as tmp:
            c = self.cache(tmp, {self.A: 100, self.B: 200, self.C: 999, self.D: 50})
            cat = fake_catalog([(*self.A, 100), (*self.B, 200), (*self.C, 300)])    # D: an older version
            self.assertEqual(game.leftovers(c, [cat]), [("/".join(self.C), 999, 300)])

    def test_an_unreadable_catalog_never_removes_anything(self):
        from limbus_skins import game
        with tempfile.TemporaryDirectory() as tmp:
            c = self.cache(tmp, {self.A: 100, self.B: 200, self.C: 300})
            self.assertIsNone(game.leftovers(c, []))                                  # no catalog
            self.assertIsNone(game.leftovers(c, [b"\x00" * 4096]))                    # its layout changed
            wrong = fake_catalog([(*self.A, 1), (*self.B, 2), (*self.C, 3)])
            self.assertIsNone(game.leftovers(c, [wrong]))                             # everything "modded": no

    def test_the_catalogs_are_the_downloaded_one_and_the_shipped_one(self):
        from limbus_skins import game
        with tempfile.TemporaryDirectory() as tmp:
            c = self.cache(tmp, {self.A: 100})
            self.put_catalog(tmp, b"downloaded")
            g = os.path.join(tmp, "LimbusCompany_Data")
            os.makedirs(os.path.join(g, "StreamingAssets", "aa"))
            with open(os.path.join(g, "StreamingAssets", "aa", "catalog.bin"), "wb") as f:
                f.write(b"shipped")
            self.assertEqual(game.catalogs(c, g), [b"downloaded", b"shipped"])

    def test_leftovers_go_and_the_game_downloads_its_own(self):
        from limbus_skins import game
        with tempfile.TemporaryDirectory() as tmp:
            c = self.cache(tmp, {self.A: 100, self.B: 200, self.C: 999})
            self.put_catalog(tmp, fake_catalog([(*self.A, 100), (*self.B, 200), (*self.C, 300)]))
            data = os.path.join(tmp, "data")
            sess = mods.Session(c, data)
            said = []
            with mock.patch.object(mods, "game_running", return_value=True):
                with self.assertRaises(mods.ModError):                        # never under the running game
                    sess.heal_leftovers(log=said.append)
            self.assertTrue(os.path.isdir(os.path.join(c, *self.C)))
            self.assertEqual(sess.heal_leftovers(log=said.append), 1)
            self.assertFalse(os.path.exists(os.path.join(c, *self.C)))           # gone: fetched again, stock
            self.assertTrue(os.path.isfile(os.path.join(c, *self.A, "__data")))  # the rest untouched
            self.assertIn("/".join(self.C), said[-1])
            with mock.patch.object(game, "leftovers", side_effect=AssertionError("checked again")):
                self.assertEqual(sess.heal_leftovers(log=said.append), 0)     # nothing changed: not again
            with open(os.path.join(c, *self.B, "__data"), "ab") as f:
                f.write(b"modded")                                            # something wrote a game file
            self.assertEqual(sess.heal_leftovers(log=said.append), 1)
            self.assertFalse(os.path.exists(os.path.join(c, *self.B)))

    def test_a_kept_original_goes_back_instead_of_being_downloaded_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            c = self.cache(tmp, {self.A: 100, self.C: 999})
            self.put_catalog(tmp, fake_catalog([(*self.A, 100), (*self.C, 300)]))
            data, orig = os.path.join(tmp, "data"), os.path.join(tmp, "orig")
            os.makedirs(data)
            with open(orig, "wb") as f:
                f.write(b"O" * 300)
            with open(os.path.join(data, "kept.json"), "w") as f:
                json.dump({"/".join(self.C): orig}, f)
            sess = mods.Session(c, data)
            self.assertEqual(sess.heal_leftovers(log=lambda *a: None, leave_kept=True), 0)      # only looking
            self.assertEqual(os.path.getsize(os.path.join(c, *self.C, "__data")), 999)
            self.assertEqual(sess.heal_leftovers(log=lambda *a: None), 1)
            with open(os.path.join(c, *self.C, "__data"), "rb") as f:
                self.assertEqual(f.read(), b"O" * 300)

    def test_status_and_restore_check_the_game_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            c = self.cache(tmp, {self.A: 100, self.B: 200, self.C: 999})
            self.put_catalog(tmp, fake_catalog([(*self.A, 100), (*self.B, 200), (*self.C, 300)]))
            g = os.path.join(tmp, "LimbusCompany_Data")
            os.makedirs(g)
            env = {"XDG_CONFIG_HOME": tmp, "XDG_DATA_HOME": tmp, "APPDATA": tmp, "LOCALAPPDATA": tmp,
                   "LIMBUS_GAME": g, "LIMBUS_CACHE": c}
            with mock.patch.dict(os.environ, env), mock.patch.object(mods, "game_running", return_value=False), \
                    mock.patch("sys.stdout"), mock.patch("sys.stderr"):
                self.assertEqual(cli.main(["status"]), 0)
                self.assertFalse(os.path.exists(os.path.join(c, *self.C)))
                os.makedirs(os.path.join(c, *self.C))
                with open(os.path.join(c, *self.C, "__data"), "wb") as f:
                    f.write(b"x" * 5)                                         # left behind again
                self.assertEqual(cli.main(["restore"]), 0)
                self.assertFalse(os.path.exists(os.path.join(c, *self.C)))

    def test_run_with_every_skin_off_plays_the_game_as_it_ships(self):
        with tempfile.TemporaryDirectory() as tmp:
            c = self.cache(tmp, {self.A: 100})
            g = os.path.join(tmp, "LimbusCompany_Data")
            os.makedirs(g)
            mark = os.path.join(tmp, "played")
            launcher = os.path.join(tmp, "play.sh")
            with open(launcher, "w") as f:
                f.write(f"#!/bin/sh\necho \"$@\" > '{mark}'\nexit 3\n")
            os.chmod(launcher, 0o755)
            env = {"XDG_CONFIG_HOME": tmp, "XDG_DATA_HOME": tmp, "APPDATA": tmp, "LOCALAPPDATA": tmp,
                   "LIMBUS_GAME": g, "LIMBUS_CACHE": c}
            with mock.patch.dict(os.environ, env), mock.patch.object(mods, "game_running", return_value=False), \
                    mock.patch("sys.stdout"), mock.patch("sys.stderr"):
                self.assertEqual(cli.main(["off", "all"]), 0)
                self.assertEqual(cli.main(["run", "--yes", "--", launcher, "join"]), 3)
                with open(mark) as f:
                    self.assertEqual(f.read(), "join\n")
                with self.assertRaises(SystemExit):
                    cli.main(["apply", "--client", tmp])


class Rebuilds(unittest.TestCase):
    SK = {"ahab": {"identity": 10808, "kind": "repaint", "source": "x"},
          "kira": {"identity": 10814, "kind": "helper"}}

    def _built(self, root, boss):
        from limbus_skins.build import FORMAT, broken_setting, buffs_key
        cache = os.path.join(root, "cache")
        os.makedirs(os.path.join(cache, "a", "b"))
        for folder, extra in (("ahab", {}), ("helpers", {"skins": [], "skills": boss, "buffs": buffs_key(broken_setting())})):
            os.makedirs(os.path.join(root, "data", "built", folder))
            with open(os.path.join(root, "data", "built", folder, "manifest.json"), "w") as f:
                json.dump(dict({"format": FORMAT, "files": ["a/b"]}, **extra), f)
        return os.path.join(root, "data"), cache

    def test_a_tints_other_body_is_its_own_folder_after_the_skin(self):
        # Greencliff's green Wild Hunt lives apart: if vergilius-wildhunt holds Wild Hunt's file,
        # only that part is skipped, not Greencliff himself (a friend's "on all" lost him whole)
        from limbus_skins import build
        with tempfile.TemporaryDirectory() as tmp:
            for folder in ("greencliff", "greencliff.forms", "vergilius-wildhunt"):
                os.makedirs(os.path.join(tmp, "built", folder, "files"))
            labels = [label for label, _ in build.built_dirs(tmp, ["vergilius-wildhunt", "greencliff"])]
            self.assertEqual(labels, ["vergilius-wildhunt", "greencliff", "greencliff.forms"])

    def test_boss_choice_changes_rebuild_and_nothing_else_does(self):
        for built, want, stale in (([], set(), []), ([], {"ahab"}, ["ahab"]),
                                   (["ahab"], {"ahab"}, []), (["ahab"], set(), [])):
            with tempfile.TemporaryDirectory() as tmp:
                data, cache = self._built(tmp, built)
                self.assertEqual(cli._need_build(["ahab"], self.SK, data, cache, want), stale, (built, want))

    def test_a_kit_that_is_built_is_not_built_again(self):
        # 2026-11-18: kits were missing from the shared file's "skins", so every launch rebuilt all
        # 94 skins (6 minutes); the build lists them now, and a launch with nothing new builds nothing
        sk = dict(self.SK, roland={"identity": 10107, "kind": "kit", "moves": {"1": {}}})
        with tempfile.TemporaryDirectory() as tmp:
            data, cache = self._built(tmp, ["roland"])
            with open(os.path.join(data, "built", "helpers", "manifest.json")) as f:
                man = json.load(f)
            man["skins"] = ["kira", "roland"]
            with open(os.path.join(data, "built", "helpers", "manifest.json"), "w") as f:
                json.dump(man, f)
            self.assertEqual(cli._need_build(["kira", "roland"], sk, data, cache, set()), [])
            man["skins"] = ["kira"]                                    # as the old build wrote it
            with open(os.path.join(data, "built", "helpers", "manifest.json"), "w") as f:
                json.dump(man, f)
            self.assertTrue(cli._need_build(["kira", "roland"], sk, data, cache, set()))

    def test_changed_buffs_rebuild_the_shared_file(self):
        sk = dict(self.SK, roland={"identity": 10107, "kind": "kit", "moves": {"1": {}}})
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": os.path.join(tmp, "cfg"), "APPDATA": os.path.join(tmp, "cfg")}):
            data, cache = self._built(tmp, ["roland"])
            path = os.path.join(data, "built", "helpers", "manifest.json")
            with open(path) as f:
                man = json.load(f)
            man["skins"] = ["roland"]
            with open(path, "w") as f:
                json.dump(man, f)
            self.assertEqual(cli._need_build(["roland"], sk, data, cache, set()), [])
            from limbus_skins import buffs
            buffs.change("hp", "3")                                    # the menu's Buffs page
            self.assertEqual(cli._need_build(["roland"], sk, data, cache, set()), ["roland"])

    def test_dropped_boss_skills_leave_a_helper_file_that_is_swapped_in(self):
        with tempfile.TemporaryDirectory() as tmp:
            data, cache = self._built(tmp, ["ahab"])
            self.assertIn("kira", cli._need_build(["ahab", "kira"], self.SK, data, cache, set()))


class Locked(unittest.TestCase):
    SK = {"ahab": {"identity": 10808, "kind": "repaint", "becomes": "Ahab"},
          "kali": {"identity": 10410, "kind": "repaint", "becomes": "Kali", "unlock": "black-forest"}}

    def test_a_locked_skin_is_out_of_sight_and_never_active(self):
        st = {"on": ["ahab", "kali", "gebura"], "unlocked": []}           # gebura: an old name, gone
        visible, locked = cli.unlocked(self.SK, st)
        self.assertEqual((sorted(visible), locked), (["ahab"], {"kali"}))
        self.assertEqual(st["on"], ["ahab"])                           # not swapped in while locked
        self.assertEqual(sorted(cli.select(["all"], visible)), ["ahab"])
        with self.assertRaises(SystemExit) as e:
            cli.refuse_locked(["Kali"], locked, self.SK)
        self.assertIn("is locked", str(e.exception))

    def test_unlocked_it_is_an_ordinary_skin(self):
        st = {"on": ["kali"], "unlocked": ["black-forest"]}
        visible, locked = cli.unlocked(self.SK, st)
        self.assertEqual((sorted(visible), locked, st["on"]), (["ahab", "kali"], set(), ["kali"]))
        cli.refuse_locked(["kali"], locked, self.SK)                   # no complaint

    def test_the_locked_skins_are_written_down_for_the_black_forest(self):
        sk = dict(self.SK, roland={"identity": 10115, "kind": "kit", "becomes": "Roland", "unlock": "black-forest",
                                   "title": "Roland's pages"})
        with tempfile.TemporaryDirectory() as data:
            cli.write_locks(data, sk)
            path = os.path.join(data, "locks.json")
            with open(path, encoding="utf-8") as f:
                self.assertEqual(json.load(f), {"black-forest": ["Roland's pages", "kali"]})   # by identity; key without a title
            before = os.stat(path).st_mtime_ns
            cli.write_locks(data, sk)
            self.assertEqual(os.stat(path).st_mtime_ns, before)        # unchanged: not rewritten

    def test_a_patchlc_only_skin_is_out_of_sight_elsewhere_and_stays_on_for_it(self):
        # the "only": "patchlc" mechanism (Gebura used it 2026-11-04 to 11-09)
        sk = dict(self.SK, kali={"identity": 10410, "kind": "repaint", "becomes": "Kali", "only": "patchlc"})
        with tempfile.TemporaryDirectory() as cfg, mock.patch.object(cli.paths, "home_dirs", return_value=(cfg, cfg)), \
                mock.patch.dict(os.environ, {"LIMBUS_SKINS_PATCHLC": ""}):
            st = {"on": ["ahab", "kali"]}
            visible, locked = cli.unlocked(sk, st)
            self.assertEqual((sorted(visible), locked, st["on"]), (["ahab"], {"kali"}, ["ahab"]))   # not here
            with self.assertRaises(SystemExit) as e:
                cli.refuse_locked(["kali"], locked, sk)
            self.assertIn("only for patchlc", str(e.exception))
            cli._save_state(st)                                    # e.g. `limbus-skins on x` outside patchlc
            with open(os.path.join(cfg, "state.json")) as f:
                self.assertEqual(json.load(f)["on"], ["ahab", "kali"])        # still on, for patchlc
            os.environ["LIMBUS_SKINS_PATCHLC"] = "1"
            st = {"on": ["ahab", "kali"]}
            visible, locked = cli.unlocked(sk, st)
            self.assertEqual((sorted(visible), locked, st["on"]), (["ahab", "kali"], set(), ["ahab", "kali"]))

    def test_every_skin_is_public(self):
        # friend, 2026-11-09: "make everything public skins and everything i want it out!"
        from limbus_skins.build import catalog
        skins = catalog()
        self.assertEqual({k for k, s in skins.items() if s.get("only")}, set())
        self.assertTrue({"kali", "kali-id", "roland"} <= set(skins))

    def test_nothing_waits_for_the_black_forest_any_more(self):
        # friend, 2026-11-04: "remove the black forest" - every boss, ally and kit is open from the start
        from limbus_skins.build import catalog
        skins = catalog()
        self.assertEqual({k for k, s in skins.items() if s.get("unlock") or s.get("ally_unlock")}, set())
        self.assertTrue({"kali", "kali-id", "vergilius-id", "roland", "dulcinea-id", "rien-id"} <= set(skins))


class LaunchArgs(unittest.TestCase):
    def test_flags_before_the_separator_only(self):
        self.assertEqual(cli.split_launch(["--yes", "--", "play.sh", "--yes"]), (True, ["play.sh", "--yes"]))
        self.assertEqual(cli.split_launch(["--", "steam", "-applaunch", "1973530"]), (False, ["steam", "-applaunch", "1973530"]))
        self.assertEqual(cli.split_launch(["--yes"]), (True, []))
        self.assertEqual(cli.split_launch([]), (False, []))


class Paths(unittest.TestCase):
    def test_library_folders(self):
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "steamapps"))
            with open(os.path.join(root, "steamapps", "libraryfolders.vdf"), "w") as f:
                f.write('"libraryfolders"\n{\n "0" { "path" "/a/Steam" }\n "1" { "path" "D:\\\\Games\\\\Steam" }\n}\n')
            self.assertEqual(paths.libraries(root), [root, "/a/Steam", "D:\\Games\\Steam"])

    def test_overrides_win(self):
        with tempfile.TemporaryDirectory() as g, tempfile.TemporaryDirectory() as c:
            with mock.patch.dict(os.environ, {"LIMBUS_GAME": g, "LIMBUS_CACHE": c}):
                self.assertEqual(paths.find(), (g, c))


class Repaint(unittest.TestCase):
    POS_UV = [{"stream": 0, "offset": 0, "format": 0, "dimension": 3}] + \
             [{"stream": 0, "offset": 0, "format": 0, "dimension": 0}] * 3 + \
             [{"stream": 1, "offset": 0, "format": 0, "dimension": 2}]

    def test_vertex_data_matches_the_games_layout(self):
        verts, idx, _ = repaint.quad(100, 200, 0.5, 0.0, 100.0)
        self.assertEqual(len(repaint.vertex_bytes(verts, self.POS_UV)), 4 * (12 + 8))
        self.assertEqual(len(idx), 12)

    def test_frame_names(self):
        self.assertEqual(repaint.kind_of("skill1_5_b")[0], "S1")
        self.assertEqual(repaint.kind_of("skill5_4_e")[0], "S5e")
        self.assertEqual(repaint.kind_of("gud_b")[0], "gud")
        self.assertIsNone(repaint.kind_of("pin_a_1")[0])
        # numbered effect layers are effects too (Sinclair's skill3_11_e1 took Nothing There's body)
        self.assertEqual(repaint.kind_of("skill3_11_e1")[0], "S3e")
        self.assertEqual(repaint.kind_of("skill1_10_e2")[0], "S1e")
        self.assertEqual(repaint.kind_of("skill2_11,13")[0], "S2")
        self.assertTrue(repaint.fx_like("skill_1_e2") and not repaint.fx_like("skill1_11~13"))

    def test_nothing_there_has_the_twilight_song(self):
        # friend, 11-25: "put the song i gave for you for the bird fight for the nothing there fight too"
        from limbus_skins.build import catalog
        f = catalog()
        nt, tw = f["nothing-there"]["music"], f["twilight"]["music"]
        self.assertEqual((nt["dungeon"], nt["file"], nt["second"]), (16, tw["file"], tw["second"]))

    def test_pack_uses_each_pages_size(self):
        placed = repaint.pack([(1000, 900), (1000, 900), (500, 500)], [(2048, 1024), (2048, 2048)])
        self.assertEqual([p[0] for p in placed], [0, 0, 1])
        self.assertIsNone(repaint.pack([(3000, 10)], [(2048, 2048)]))

    def test_head_grows_the_canvas_instead_of_clipping(self):
        from PIL import Image
        frame = Image.new("RGBA", (100, 100), (20, 20, 20, 255))
        art = Image.new("RGBA", (200, 80), (255, 255, 255, 255))
        out, (left, top) = repaint.paint_head(frame, [50, 10, 60], art, width=1.9)
        self.assertGreater(top, 0)
        self.assertEqual(out.height, 100 + top)
        self.assertEqual(out.getpixel((50 + left, 10 + top))[:3], (255, 255, 255))


class LayeredBodies(unittest.TestCase):
    def test_a_body_drawn_in_layers_is_recognised(self):
        # The Middle Nursefather Outis (11115) draws each move as parts (s1_f3_l2_p4, ..._b): a
        # repaint redrew only its whole frames and the parts stayed, his own art round Matthias
        from limbus_skins import repaint
        self.assertTrue(repaint.layered(["skill1_1", "s1_f1_l1_p1", "s1_f1_l1_b", "idle_f1_l1_p2"]))
        self.assertFalse(repaint.layered(["skill1_1", "idle", "dmg", "skill3_10_e", "1"]))


class Spine(unittest.TestCase):
    ATLAS = "a.png\nsize:100,50\nfilter:Linear,Linear\npma:true\nhead\nbounds:10,5,20,30\nrotate:90\nbody\nxy: 40, 0\nsize: 10, 10\norig: 12, 12\noffset: 1, 1\nrotate: false\n"
    DOC = {"skeleton": {"spine": "4.0.64"}, "bones": [{"name": "root"}, {"name": "b", "parent": "root", "y": 10}],
           "slots": [{"name": "head", "bone": "b", "attachment": "head"}],
           "skins": [{"name": "on", "attachments": {"head": {"head": {"width": 20, "height": 30}}}}],
           "ik": [{"name": "k", "bones": ["b"], "target": "root"}],
           "animations": {"idle": {"bones": {"b": {"rotate": [{"value": 1}]}},
                                   "deform": {"on": {"head": {"head": [{}]}}}}}}

    def test_atlas_round_trip_both_formats(self):
        pages = spine.parse_atlas(self.ATLAS)
        self.assertEqual(spine.page_size(pages[0]), (100, 50))
        self.assertEqual(spine.region_geom(pages[0]["regions"][0])[:5], (10, 5, 20, 30, 90))
        self.assertEqual(spine.region_geom(pages[0]["regions"][1]), (40, 0, 10, 10, 0, 1, 1, 12, 12))
        self.assertEqual(spine.parse_atlas(spine.format_atlas(pages)), pages)

    def test_frame_swap_keeps_names_the_game_looks_up(self):
        d = spine.frame_swap(self.DOC, [("lsk0", {"width": 5, "height": 5}), ("lsk1", {"width": 5, "height": 5})], 1.0)
        self.assertEqual([b["name"] for b in d["bones"]], ["root", "b", spine.BONE])
        self.assertEqual(d["ik"], self.DOC["ik"])
        self.assertIn("idle", d["animations"])
        self.assertNotIn("deform", d["animations"]["idle"])        # it names a part that is gone
        self.assertEqual(d["skins"][0]["name"], "default")           # new parts resolve under any skin
        self.assertEqual({s["name"] for s in d["skins"]}, {"default", "on"})
        self.assertNotIn("attachment", d["slots"][0])
        keys = d["animations"]["idle"]["slots"][spine.SLOT]["attachment"]
        self.assertEqual([k["name"] for k in keys], ["lsk0", "lsk1", "lsk0", "lsk1", "lsk0"])
        self.assertEqual(keys[-1]["time"], 2.0)                      # looped to one full breath
        self.assertIn(spine.BONE, d["animations"]["idle"]["bones"])
        self.assertEqual(self.DOC["slots"][0]["attachment"], "head")  # the original is untouched

    def test_region_attachment_placement(self):
        # sprite-renderer space -> skeleton units: shift by 1 unit, 1/0.5 units per skeleton unit
        a = spine.region_attachment((2, 0, 0, 2, 2, 0), -1, 0, 1, 4)
        self.assertEqual(a, {"x": 2.0, "y": 4.0, "width": 4.0, "height": 8.0})
        m = spine.region_attachment((-2, 0, 0, 2, 0, 0), -1, 0, 1, 4)   # mirrored body
        self.assertEqual(m["scaleX"], -1)
        self.assertNotIn("rotation", m)
        self.assertEqual(spine.mul(spine.inv((2, 0, 0, 3, 5, 7)), (2, 0, 0, 3, 5, 7)), (1, 0, 0, 1, 0, 0))

    def test_head_effects(self):
        doc = {"bones": [{"name": "root"}, {"name": "b", "parent": "root"}],
               "slots": [{"name": "coat", "bone": "b", "attachment": "coat"}, {"name": "head", "bone": "b", "attachment": "head"}],
               "skins": [{"name": "default", "attachments": {"head": {"head": {"x": 10, "y": 50, "width": 20, "height": 20},
                                                                      "blink": {"x": 12, "y": 50, "width": 20, "height": 20}}}}],
               "animations": {"animation": {"bones": {"b": {"translate": [{}, {"time": 2, "y": 3}]}},
                                            "slots": {"head": {"attachment": [{"time": 1, "name": "blink"}]}}}}}
        fx = {"glow": {"low": 0.3, "high": 0.7}, "glow_size": (30, 30), "motes": 2, "mote_size": 3, "flutter": 0.05}
        spine.head_effects(doc, "head", (20, 20), 0.0, fx)
        names = [s["name"] for s in doc["slots"]]
        self.assertEqual(names, ["coat", spine.GLOW, "head", spine.MOTE + "1", spine.MOTE + "2"])   # glow behind, motes in front
        bone = next(b for b in doc["bones"] if b["name"] == spine.HEAD_BONE)
        self.assertEqual((bone["parent"], bone["x"], bone["y"]), ("b", 10, 50))
        atts = doc["skins"][0]["attachments"]["head"]
        self.assertEqual((atts["head"]["x"], atts["head"]["y"]), (0, 0))   # same place, now on its own bone
        self.assertEqual((atts["blink"]["x"], atts["blink"]["y"]), (2, 0))
        a = doc["animations"]["animation"]
        self.assertEqual(a["slots"]["head"]["attachment"][0]["name"], "head")   # no blinking back to the old head
        self.assertEqual(a["bones"][spine.HEAD_BONE]["scale"][-1]["time"], 2.0)
        self.assertEqual(spine._color_at(a["slots"][spine.GLOW]["rgba"], 1.0), spine._hex(0.7))

    def test_motes_loop_seamlessly(self):
        for phase in (0.0, 1 / 3, 2 / 3):
            move, rgba = spine._mote_keys(2.0, phase, rise=10, drift=1)
            self.assertEqual(move[-1]["time"], 2.0)
            start = spine._lerp_keys(move, 0.0, ["x", "y"], [0, 0])
            end = spine._lerp_keys(move, 2.0, ["x", "y"], [0, 0])
            if phase:
                self.assertEqual([round(v, 2) for v in start], [round(v, 2) for v in end])
            for t in (0.0, 2.0):                       # whenever it jumps, it is invisible
                if not phase:
                    self.assertEqual(spine._color_at(rgba, t)[6:], "00")

    def test_render_setup_pose(self):
        from PIL import Image
        pages = spine.parse_atlas("a.png\nsize:20,20\nhead\nbounds:0,0,20,20\n")
        img, _ = spine.render({"bones": [{"name": "root"}], "slots": [{"name": "s", "bone": "root", "attachment": "head"}],
                               "skins": [{"name": "default", "attachments": {"s": {"head": {"width": 40, "height": 40}}}}]},
                              pages, {"a.png": Image.new("RGBA", (20, 20), (255, 0, 0, 255))}, ppu=1)
        self.assertEqual(img.getpixel((img.width // 2, img.height // 2)), (255, 0, 0, 255))


class Rigs(unittest.TestCase):
    """Borrowing a character's own idle rig: mirroring it, merging it, checking it."""

    @staticmethod
    def rig():
        """A small source rig: rotated and sheared bones, every inherit mode, a region, a
        plain mesh, a mesh weighted to two bones, a linked mesh in a second skin, one- and
        two-bone IK and a transform constraint."""
        return {
            "skeleton": {"spine": "4.0.64", "x": -10, "width": 30},
            "bones": [{"name": "root"},
                      {"name": "hip", "parent": "root", "x": 5, "y": 20, "rotation": 30, "shearX": 4},
                      {"name": "arm", "parent": "hip", "x": 12, "rotation": -50, "scaleX": 1.2, "length": 9},
                      {"name": "hand", "parent": "arm", "x": 8, "transform": "noRotationOrReflection"},
                      {"name": "aim", "parent": "root", "x": 30, "y": 12},
                      {"name": "leg", "parent": "hip", "x": -3, "y": -6, "rotation": -100, "length": 10},
                      {"name": "foot", "parent": "leg", "x": 10, "rotation": 40, "length": 8, "transform": "noScale"},
                      {"name": "heel", "parent": "foot", "x": 3, "transform": "onlyTranslation"},
                      {"name": "toe", "parent": "foot", "x": 6, "rotation": 15, "transform": "noScaleOrReflection"},
                      {"name": "step", "parent": "root", "x": 9, "y": -4}],
            "slots": [{"name": "body", "bone": "hip", "attachment": "body"},
                      {"name": "cloth", "bone": "hip", "attachment": "cloth"},
                      {"name": "sleeve", "bone": "arm", "attachment": "sleeve"},
                      {"name": "glove", "bone": "hand", "attachment": "glove"},
                      {"name": "boot", "bone": "heel", "attachment": "body"},
                      {"name": "nail", "bone": "toe", "attachment": "body"}],
            "ik": [{"name": "reach", "order": 0, "bones": ["arm"], "target": "aim"},
                   {"name": "walk", "order": 2, "bones": ["leg", "foot"], "target": "step", "bendPositive": False}],
            "transform": [{"name": "follow", "order": 1, "bones": ["hand"], "target": "hip",
                           "rotation": 20, "x": 3, "y": 4, "shearY": 5, "mixRotate": 0.5, "mixX": 0.7}],
            "skins": [
                {"name": "default", "attachments": {
                    "body": {"body": {"x": 3, "y": 1, "rotation": 15, "width": 10, "height": 20, "scaleY": 1.5}},
                    "boot": {"body": {"x": 1, "rotation": -30, "width": 4, "height": 3}},
                    "nail": {"body": {"y": 1, "width": 2, "height": 2}},
                    "cloth": {"cloth": {"type": "mesh", "uvs": [0, 0, 1, 0, 1, 1], "triangles": [0, 1, 2],
                                        "vertices": [0, 0, 6, -2, 4, 7], "hull": 3}},
                    "sleeve": {"sleeve": {"type": "mesh", "uvs": [0, 0, 1, 0, 1, 1], "triangles": [0, 1, 2], "hull": 3,
                                          "vertices": [2, 1, 1, 2, 0.5, 2, 2, 0.5, 0.5, 1, 2, 3, 4, 1, 1, 1, 5, 6, 1]}}}},
                {"name": "basic", "attachments": {
                    "glove": {"glove": {"type": "linkedmesh", "skin": "basic", "parent": "base", "path": "gloveart"},
                              "base": {"type": "mesh", "uvs": [0, 0, 1, 0, 1, 1], "triangles": [0, 1, 2],
                                       "vertices": [0, 0, 2, 0, 2, 2], "hull": 3}}}},
                {"name": "spare", "attachments": {"body": {"body": {"width": 1, "height": 1}}}}],
            "animations": {"idle": {
                "bones": {"hip": {"rotate": [{"value": 10, "curve": [0.3, 10, 0.6, 20]}, {"time": 1, "value": 20}],
                                  "translate": [{"x": 4, "y": 2, "curve": [0.3, 4, 0.6, 6, 0.3, 2, 0.6, 3]},
                                                {"time": 1, "x": 6, "y": 3}],
                                  "shear": [{"x": 2, "y": 3}]}},
                "slots": {"body": {"attachment": [{"name": "body"}]}},
                "ik": {"reach": [{"mix": 1}]},
                "deform": {"basic": {"glove": {"base": [{"offset": 1, "vertices": [5, 6, 7]}]}}},
                "drawOrder": [{"time": 0.5, "offsets": [{"slot": "body", "offset": 1}]}],
                "events": [{"name": "step"}]}},
            "events": {"step": {}}}

    def test_mirror_reflects_every_point(self):
        # the live rig against its baked, mirrored copy through the idle: every corner of
        # every part lands on its mirror image (IK, inherit modes and constraints included),
        # the picture on it unchanged
        mirrored = spine.mirror_x(spine.bake_ik(self.rig(), "idle"))
        self.assertEqual(mirrored["ik"], [])
        for anim, t in (("idle", 0.0), ("idle", 0.4), ("idle", 0.6), ("idle", 1.0)):
            before = spine.setup_triangles(self.rig(), anim=anim, t=t)
            after = spine.setup_triangles(mirrored, anim=anim, t=t)
            self.assertEqual(len(before), len(after))
            for (n0, pts0, uv0, _, _), (n1, pts1, uv1, _, _) in zip(before, after):
                self.assertEqual((n0, uv0), (n1, uv1))
                for (x0, y0), (x1, y1) in zip(pts0, pts1):
                    self.assertAlmostEqual(x1, -x0, delta=1e-3, msg=f"{n0} at {anim} {t}")
                    self.assertAlmostEqual(y1, y0, delta=1e-3, msg=f"{n0} at {anim} {t}")

    def test_ik_points_the_bone_at_its_target(self):
        doc = {"bones": [{"name": "root"}, {"name": "arm", "parent": "root", "length": 5},
                         {"name": "aim", "parent": "root", "x": 0, "y": 10}],
               "slots": [], "ik": [{"name": "k", "bones": ["arm"], "target": "aim"}]}
        a, b, c, d, x, y = spine.pose(doc)[0]["arm"]
        self.assertAlmostEqual(math.degrees(math.atan2(c, a)), 90, places=6)
        legs = {"bones": [{"name": "root"}, {"name": "thigh", "parent": "root", "length": 10},
                          {"name": "shin", "parent": "thigh", "x": 10, "length": 10},
                          {"name": "goal", "parent": "root", "x": 12, "y": 4}],
                "slots": [], "ik": [{"name": "k", "bones": ["thigh", "shin"], "target": "goal"}]}
        w = spine.pose(legs)[0]
        a, b, c, d, x, y = w["shin"]
        self.assertAlmostEqual(x + a * 10, 12, places=4)         # the shin's tip reaches the goal
        self.assertAlmostEqual(y + c * 10, 4, places=4)

    def test_mirror_keys_constraints_and_deforms(self):
        with self.assertRaises(spine.SpineError):
            spine.mirror_x(self.rig())                           # live IK would bend the wrong way
        d = spine.mirror_x(spine.bake_ik(self.rig(), "idle"))
        hip = d["animations"]["idle"]["bones"]["hip"]
        self.assertEqual(hip["rotate"][0], {"value": -10, "curve": [0.3, -10, 0.6, -20]})
        self.assertEqual(hip["translate"][0], {"x": -4, "y": 2, "curve": [0.3, -4, 0.6, -6, 0.3, 2, 0.6, 3]})
        self.assertEqual(hip["shear"][0], {"x": -2, "y": -3})
        self.assertEqual({k: d["transform"][0][k] for k in ("rotation", "x", "y", "shearY")},
                         {"rotation": -20, "x": -3, "y": 4, "shearY": -5})
        self.assertEqual(d["transform"][0]["order"], 0)         # orders close up once the IK is gone
        # offset 1: the list starts on a y, so only the 2nd value is an x
        self.assertEqual(d["animations"]["idle"]["deform"]["basic"]["glove"]["base"][0]["vertices"], [5, -6, 7])
        self.assertEqual(d["skins"][0]["attachments"]["body"]["body"]["scaleX"], -1.0)
        self.assertEqual(d["skeleton"]["x"], -20)

    def target(self):
        return {"skeleton": {"spine": "4.0.64"},
                "bones": [{"name": "root"}, {"name": "spine", "parent": "root"}],
                "slots": [{"name": "torso", "bone": "spine", "attachment": "torso"}],
                "ik": [{"name": "lean", "order": 0, "bones": ["spine"], "target": "root"}],
                "skins": [{"name": "default", "attachments": {"torso": {"torso": {"width": 5, "height": 5}}}}],
                "animations": {"animation": {"bones": {"spine": {"rotate": [{"value": 3}]}}}}}

    def regions(self):
        return {"body", "cloth", "sleeve", "base", "gloveart"}

    def test_transplant_keeps_the_target_names_and_brings_the_rig(self):
        d = spine.transplant(self.target(), self.rig(), 7, -2, "idle", skin="basic", names=["animation"])
        p = spine.PREFIX
        names = [b["name"] for b in d["bones"]]
        self.assertEqual(names[:2], ["root", "spine"])                # the game still finds its own bones
        self.assertEqual(names[2:6], [p + "root", p + "hip", p + "arm", p + "hand"])
        root = d["bones"][2]
        self.assertEqual((root["parent"], root["x"], root["y"]), ("root", 7, -2))
        self.assertEqual(d["slots"][0], {"name": "torso", "bone": "spine"})   # hidden, still there
        self.assertEqual(set(d["animations"]), {"animation"})
        self.assertNotIn("events", d["animations"]["animation"])
        self.assertEqual(set(d["animations"]["animation"]["bones"]), {p + "hip"})
        self.assertEqual([c["order"] for c in d["ik"] + d["transform"]], [0, 1, 3, 2])   # 0..n-1, source order kept
        default = d["skins"][0]["attachments"]
        self.assertNotIn("torso", default)
        # weighted vertices name bones by index: two target bones come first now
        self.assertEqual(default[p + "sleeve"]["sleeve"]["vertices"],
                         [2, 3, 1, 2, 0.5, 4, 2, 0.5, 0.5, 1, 4, 3, 4, 1, 1, 3, 5, 6, 1])
        # the starting skin is folded into the default one, its linked mesh with it
        glove = default[p + "glove"]["glove"]
        self.assertEqual(glove["type"], "linkedmesh")
        self.assertNotIn("skin", glove)
        self.assertIn("default", d["animations"]["animation"]["deform"])
        self.assertEqual([s["name"] for s in d["skins"]], ["default"])   # the spare look stays behind
        self.assertEqual(d["animations"]["animation"]["drawOrder"][0]["offsets"][0]["slot"], p + "body")
        spine.check(d, self.regions())

    def test_a_target_we_already_rewrote_is_refused(self):
        # a modded copy left in the game's cache must fail the build, not freeze the idle
        spine.refuse_modded(self.target())
        d = spine.transplant(self.target(), self.rig(), 0, 0, "idle", skin="basic", names=["animation"])
        with self.assertRaises(spine.ModdedCopy):
            spine.refuse_modded(d)
        self.assertFalse(issubclass(spine.ModdedCopy, spine.SpineError))   # never caught as "frames instead"

    def test_transplant_maps_matching_skins(self):
        t = self.target()
        t["skins"] += [{"name": "1", "attachments": {}}, {"name": "2", "attachments": {}}]
        r = self.rig()
        r["skins"][1]["name"], r["skins"][2]["name"] = "lv1", "lv2"
        r["skins"][1]["attachments"]["glove"]["glove"]["skin"] = "lv1"
        r["animations"]["idle"]["deform"] = {"lv1": r["animations"]["idle"]["deform"]["basic"]}
        d = spine.transplant(t, r, 0, 0, "idle", skin="lv1", target_skin="1")
        skins = {s["name"]: s for s in d["skins"]}
        glove = skins["1"]["attachments"][spine.PREFIX + "glove"]["glove"]
        self.assertEqual(glove["skin"], "1")                          # its parent mesh moved with it
        self.assertIn(spine.PREFIX + "body", skins["2"]["attachments"])
        self.assertNotIn(spine.PREFIX + "glove", skins["default"]["attachments"])
        self.assertEqual(set(d["animations"]["animation"]["deform"]), {"1"})
        spine.check(d, self.regions())

    def test_skins_stay_with_the_frames_look(self):
        # the identity starts "a_off", which would be the source's "off" - but the source
        # starts (and is drawn in its frames) "on": keep it "on" throughout
        t = self.target()
        t["skins"] += [{"name": "a_off", "attachments": {}}, {"name": "a_on", "attachments": {}}]
        r = self.rig()
        r["skins"][1]["name"], r["skins"][2]["name"] = "on", "off"
        r["skins"][1]["attachments"]["glove"]["glove"]["skin"] = "on"
        r["animations"]["idle"]["deform"] = {"on": r["animations"]["idle"]["deform"]["basic"]}
        d = spine.transplant(t, r, 0, 0, "idle", skin="on", target_skin="a_off")
        skins = {s["name"]: s for s in d["skins"]}
        self.assertIn(spine.PREFIX + "glove", skins["default"]["attachments"])   # "on" folded in
        self.assertEqual(skins["a_off"]["attachments"], {})
        spine.check(d, self.regions())

    def test_check_refuses_what_the_game_would(self):
        good = spine.transplant(self.target(), self.rig(), 0, 0, "idle", skin="basic")
        spine.check(good, self.regions())
        with self.assertRaisesRegex(spine.SpineError, "not in the atlas"):
            spine.check(good, self.regions() - {"gloveart"})
        for breakage in (lambda d: d["bones"].reverse(),
                         lambda d: d["ik"][0].update(order=7),
                         lambda d: d["animations"]["animation"].update(deform={"default": {"lsk_body": {"nope": [{}]}}}),
                         lambda d: d["skins"][0]["attachments"]["lsk_sleeve"]["sleeve"]["vertices"].__setitem__(1, 40)):
            d = json.loads(json.dumps(good))
            breakage(d)
            with self.assertRaises(spine.SpineError):
                spine.check(d, self.regions())

    def test_pace_and_skin_names(self):
        a = spine.scale_time({"bones": {"b": {"rotate": [{"value": 1, "curve": [0.5, 1, 1.0, 2]}, {"time": 2}]}}}, 0.5)
        self.assertEqual(a["bones"]["b"]["rotate"], [{"value": 1, "curve": [0.25, 1, 0.5, 2]}, {"time": 1.0}])
        self.assertEqual(spine.skin_match("a_on", ["idle2", "off", "on"]), "on")
        self.assertEqual(spine.skin_match("2", ["lv1", "lv2", "lv3"]), "lv2")
        self.assertIsNone(spine.skin_match("blood", ["OFF", "ON"]))


class Art(unittest.TestCase):
    def test_cut_out_drops_background_and_corner_bits(self):
        from PIL import Image, ImageDraw
        im = Image.new("RGBA", (60, 60), (0, 0, 0, 255))
        d = ImageDraw.Draw(im)
        d.ellipse([15, 15, 45, 45], fill=(255, 255, 255, 255))
        d.rectangle([0, 0, 4, 4], fill=(200, 200, 255, 255))         # a rose in the corner
        out = art.cut_out(im)
        self.assertLessEqual(abs(out.width - 31), 2)
        self.assertEqual(out.getpixel((0, 0))[3], 0)
        self.assertEqual(out.getpixel((out.width // 2, out.height // 2)), (255, 255, 255, 255))

    def test_invert_swaps_light_keeps_hue(self):
        from PIL import Image
        im = Image.new("RGBA", (3, 1))
        im.putdata([(255, 255, 255, 255), (0, 0, 0, 255), (200, 160, 240, 255)])
        a, b, c = list(art.invert(im).getdata())
        self.assertEqual(a, (0, 0, 0, 255))
        self.assertEqual(b, (255, 255, 255, 255))
        self.assertGreater(c[2], c[1])                                  # still purple, now dark
        self.assertLess(sum(c[:3]), sum((200, 160, 240)))


class Frames(unittest.TestCase):
    def test_kinds(self):
        self.assertEqual(repaint.kind_of("Default")[0], "idle")
        self.assertEqual(repaint.kind_of("skill2_3_e")[0], "S2e")
        self.assertEqual(repaint.kind_of("move")[0], "move")
        self.assertIsNone(repaint.kind_of("3")[0])

    def test_split_body_keeps_idle_and_move(self):
        class S:
            def __init__(self, n): self.n = n
            def read(self): return type("R", (), {"m_Name": self.n})()
        body, fx = repaint.split_body([S("idle"), S("move"), S("skill1_2_e"), S("2")])
        self.assertEqual([x.n for x in body], ["idle", "move"])
        self.assertEqual([x.n for x in fx], ["skill1_2_e"])


class IdleSkeletons(unittest.TestCase):
    """spine.body_spines: the skeletons a body stands idle as."""

    class Obj:
        def __init__(self, pid, kind, tree, name=""):
            self.path_id, self.type, self.tree, self.name = pid, type("T", (), {"name": kind})(), tree, name

        def read_typetree(self):
            return self.tree

        def read(self):
            return type("R", (), {"m_Name": self.name})()

    def body(self, marked):
        """A body as the game ships one: a sprite renderer for its moves, and under a pivot a
        skeleton it stands idle as. `marked`: whether its Idle motion says isSpineAnim - newer
        identities do, the sinners' first ones don't."""
        ref = lambda i: {"m_FileID": 0, "m_PathID": i}  # noqa: E731
        still = {"m_LocalPosition": {"x": 0, "y": 0, "z": 0}, "m_LocalRotation": {"x": 0, "y": 0, "z": 0, "w": 1},
                 "m_LocalScale": {"x": 1, "y": 1, "z": 1}}
        O = self.Obj
        objs = [
            O(1, "GameObject", {"m_Component": [{"component": ref(2)}, {"component": ref(3)}]}),
            O(2, "Transform", dict(still, m_Children=[ref(6), ref(8)])),
            O(3, "MonoBehaviour", {"motionList": [{"_motiondetail": 18, "isSpineAnim": int(marked)}, {"_motiondetail": 7, "isSpineAnim": 0}],
                                   "_spineSkins": [ref(9), {"m_FileID": 0, "m_PathID": 0}], "sprenderer_charactermotion": ref(4)}),
            O(4, "SpriteRenderer", {"m_GameObject": ref(5), "m_FlipX": 0, "m_FlipY": 0}),
            O(5, "GameObject", {"m_Component": [{"component": ref(6)}, {"component": ref(4)}]}),
            O(6, "Transform", dict(still, m_Children=[])),
            O(7, "GameObject", {"m_Component": [{"component": ref(8)}, {"component": ref(9)}, {"component": ref(10)}]}),
            O(8, "Transform", dict(still, m_Children=[])),
            O(9, "MonoBehaviour", {"m_GameObject": ref(7), "_spine_Animation": ref(10)}),
            O(10, "MonoBehaviour", {"m_GameObject": ref(7), "skeletonDataAsset": ref(11), "initialSkinName": "", "_animationName": "idle",
                                    "timeScale": 1.0}),
            O(11, "MonoBehaviour", {"m_Name": "skeleton_SkeletonData", "atlasAssets": [ref(12)], "scale": 0.5, "skeletonJSON": ref(15)}),
            O(12, "MonoBehaviour", {"materials": [ref(13)], "atlasFile": ref(16)}),
            O(13, "Material", {"m_SavedProperties": {"m_TexEnvs": [("_MainTex", {"m_Texture": ref(14)})],
                                                     "m_Floats": [("_StraightAlphaInput", 0.0)]}}),
            O(14, "Texture2D", {}, "09_rodion"),
            O(15, "TextAsset", {}, "skeleton"),
            O(16, "TextAsset", {}, "skeleton.atlas"),
        ]
        return type("Env", (), {"objects": objs})()

    def test_a_body_stands_idle_as_its_skeleton_whether_or_not_a_motion_is_marked(self):
        from limbus_skins import spine
        for marked in (True, False):                    # the game asks only whether there is a skeleton
            rigs = spine.body_spines(self.body(marked), 1)
            self.assertEqual([(r["name"], r["animation"], sorted(r["textures"]), r["pma"]) for r in rigs],
                             [("skeleton_SkeletonData", "idle", ["09_rodion"], True)], marked)

    def test_a_sources_rig_still_goes_by_the_mark(self):
        from limbus_skins import spine
        self.assertEqual(len(spine.body_spines(self.body(True), 1, flagged=True)), 1)
        self.assertEqual(spine.body_spines(self.body(False), 1, flagged=True), [])     # what older skins borrowed stays as it was

    def test_a_body_with_no_skeleton_has_none(self):
        from limbus_skins import spine
        env = self.body(False)
        env.objects[2].tree["_spineSkins"] = []
        self.assertEqual(spine.body_spines(env, 1), [])


class NoNetwork(unittest.TestCase):
    def test_commands_that_need_no_game_touch_no_network(self):
        real = socket.socket

        def refuse(*a, **k):
            raise AssertionError("network use")
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(
                os.environ, {"XDG_CONFIG_HOME": home, "XDG_DATA_HOME": home, "APPDATA": home, "LOCALAPPDATA": home}):
            socket.socket = refuse
            try:
                with mock.patch("sys.stdout"):
                    self.assertEqual(cli.main(["list"]), 0)
                    self.assertEqual(cli.main(["on", "ahab"]), 0)
                    self.assertEqual(cli.main(["off", "all"]), 0)
                    self.assertEqual(cli.main(["help"]), 0)
                    self.assertEqual(cli.main(["--help"]), 0)
                    self.assertEqual(cli.main(["--version"]), 0)
            finally:
                socket.socket = real
            with open(os.path.join(home, "limbus-skins", "state.json")) as f:
                st = json.load(f)
            self.assertEqual(st["on"], [])


class BossSkills(unittest.TestCase):
    def setUp(self):
        from limbus_skins import helpers
        self.h = helpers
        mk = lambda i, motion, extra: {"id": i, "skillTier": 1, "skillData": [dict(  # noqa: E731
            {"gaksungLevel": 1, "skillMotion": motion, "viewType": "BATTLE", "mpUsage": 0,
             "attributeType": "VIOLET", "defaultValue": 2, "coinList": [{"scale": 1}]}, **extra),
            {"gaksungLevel": 3, "defaultValue": 3}]}
        self.skills = {1: mk(1, "S1", {}), 2: mk(2, "S2", {}), 3: mk(3, "S3", {})}
        for i, tier in ((91, 3), (92, 1), (93, 2), (94, 1)):
            self.skills[i] = {"id": i, "skillTier": tier, "skillData": [
                {"skillMotion": "S9", "attributeType": "INDIGO", "defType": "ATTACK", "defaultValue": i,
                 "coinList": [{"scale": 4}] * 3, "abilityScriptList": [{"scriptName": "EmptyBody"}]}]}
        self.skills[95] = {"id": 95, "skillTier": 1, "skillData": [{"defType": "GUARD", "skillMotion": "S4"}]}
        self.ident = {"id": 10808, "attributeList": [{"skillId": 1, "number": 3}, {"skillId": 2, "number": 2},
                                                      {"skillId": 3, "number": 1}]}
        self.unit = {"id": 81912, "attributeList": [{"skillId": i, "number": 0} for i in (95, 91, 92, 93, 94)]}

    def test_recolor_one_skill_at_every_uptie_that_names_a_sin(self):
        self.skills[3]["skillData"][1]["attributeType"] = "VIOLET"
        out = self.h.recolor_skills(self.ident, self.skills, {"3": "SHAMROCK"})
        self.assertEqual(sorted(out), [3])
        self.assertEqual([d.get("attributeType") for d in out[3]["skillData"]], ["SHAMROCK", "SHAMROCK"])
        self.assertEqual(out[3]["skillData"][0]["coinList"], [{"scale": 1}])
        self.assertEqual(self.skills[3]["skillData"][1]["attributeType"], "VIOLET")

    def test_recolor_every_skill_and_the_guard(self):
        self.ident["defenseSkillIDList"] = [95]
        out = self.h.recolor_skills(self.ident, self.skills, {"all": "SHAMROCK"})
        self.assertEqual(sorted(out), [1, 2, 3, 95])
        self.assertTrue(all(r["skillData"][0]["attributeType"] == "SHAMROCK" for r in out.values()))
        attrs, guard = self.h.boss_moveset(self.ident, self.unit, self.skills, {"S4", "S9"})   # green on a boss form
        out = self.h.recolor_skills(dict(self.ident, attributeList=attrs, defenseSkillIDList=guard),
                                    self.skills, {"all": "SHAMROCK"})
        self.assertEqual(sorted(out), [91, 92, 93, 95])                       # its own moves (a tier each), recoloured
        self.assertEqual((out[91]["skillData"][0]["attributeType"], out[91]["skillData"][0]["skillMotion"]),
                         ("SHAMROCK", "S9"))

    def test_green_ids_are_the_skills_recoloured_shamrock(self):
        self.ident["defenseSkillIDList"] = [95]
        green = self.h.recolor_skills(self.ident, self.skills, {"all": "SHAMROCK"})
        blue = self.h.recolor_skills(self.ident, self.skills, {"1": "AZURE"})
        self.assertEqual(self.h.green_ids(green), [1, 2, 3, 95])
        self.assertEqual(self.h.green_ids(blue), [])

    def test_every_skill_of_an_identity_for_green_coins_whatever_its_sin(self):
        self.ident["defenseSkillIDList"] = [95]
        self.assertEqual(self.h.all_skill_ids(self.ident), [1, 2, 3, 95])
        self.assertEqual(self.h.all_skill_ids({"attributeList": "[{'skillId': 7}]"}), [7])

    def test_skill_edits_stack_on_one_record(self):
        sins = self.h.recolor_skills(self.ident, self.skills, {"1": "SHAMROCK"})
        again = self.h.recolor_skills(self.ident, self.skills, {"2": "AZURE"}, base=sins)
        self.assertEqual(sorted(again), [2])
        self.assertEqual(sins[1]["skillData"][0]["attributeType"], "SHAMROCK")

    def test_moves_rewrite_a_skill_from_plain_data(self):
        self.skills[2]["skillData"][0]["coinList"] = [{"scale": 1}] * 3      # a three-coin skill
        moves = {"2": {"attributeType": "CRIMSON", "atkType": "PENETRATE", "defaultValue": 5, "coins": [3, 3, 3],
                       "onHit": {"buffKeyword": "Laceration", "stack": 2, "turn": 1},
                       "onUse": {"buffKeyword": "Agility", "stack": 2, "target": "Self"}}}
        out = self.h.move_skills(self.ident, self.skills, moves)
        self.assertEqual(sorted(out), [2])
        d = out[2]["skillData"]
        self.assertEqual(len(d), 1)
        d = d[0]
        self.assertEqual((d["attributeType"], d["atkType"], d["defaultValue"], d["skillMotion"]), ("CRIMSON", "PENETRATE", 5, "S2"))
        self.assertEqual([c["scale"] for c in d["coinList"]], [3, 3, 3])
        hit = d["coinList"][0]["abilityScriptList"][0]
        self.assertEqual((hit["scriptName"], hit["buffData"]["buffKeyword"], hit["buffData"]["target"],
                          hit["buffData"]["stack"], hit["buffData"]["turn"]), ("GiveBuffOnSucceedAttack", "Laceration", "Target", 2, 1))
        use = d["abilityScriptList"][0]
        self.assertEqual((use["scriptName"], use["buffData"]["buffKeyword"], use["buffData"]["target"],
                          use["buffData"]["activeRound"]), ("GiveBuffOnUse", "Agility", "Self", 1))
        self.assertEqual(self.skills[2]["skillData"][0]["attributeType"], "VIOLET")            # inputs untouched

    def test_a_move_takes_the_games_own_abilities_as_written(self):
        hit = {"scriptName": "CriticalDmgUpByRatio50"}
        out = self.h.move_skills(self.ident, self.skills, {"3": {
            "coins": [5], "level": 4, "weight": 3, "volley": True, "scripts": [{"scriptName": "ChangeSkill", "value": "@1"}],
            "coin_scripts": {"1": [hit], "all": [{"scriptName": "SuperCoin"}]}}})[3]["skillData"][0]
        self.assertEqual((out["skillLevelCorrection"], out["isRandomAreaAttack"]), (4, True))
        self.assertEqual([a["scriptName"] for a in out["abilityScriptList"]], ["DealRandomTargetAmongTargetsMTFirst", "ChangeSkill"])
        self.assertEqual(out["abilityScriptList"][1]["value"], self.h.lit(self.ident["attributeList"])[0]["skillId"])
        self.assertEqual([a["scriptName"] for a in out["coinList"][0]["abilityScriptList"]], ["CriticalDmgUpByRatio50", "SuperCoin"])
        for bad in ({"scripts": [{}]}, {"scripts": [{"scriptName": "A b"}]}, {"scripts": [{"scriptName": "A", "value": "@99"}]},
                    {"coin_scripts": {"2": [hit]}}, {"level": 99}):
            with self.assertRaises(ValueError):
                self.h.move_skills(self.ident, self.skills, {"3": dict({"coins": [5]}, **bad)})

    def test_a_move_can_strike_from_afar(self):
        out = self.h.move_skills(self.ident, self.skills, {"3": {"coins": [5], "close": "FAR", "range": 8, "duel": False}})[3]["skillData"][0]
        self.assertEqual((out["parryingCloseType"], out["range"], out["canDuel"]), ("FAR", 8, False))
        for bad in ({"close": "HERE"}, {"range": 0}, {"range": True}, {"range": 21}):
            with self.assertRaises(ValueError):
                self.h.move_skills(self.ident, self.skills, {"3": dict({"coins": [5]}, **bad)})

    def test_a_guard_can_play_the_guard_of_a_body_of_its_own(self):
        self.ident["defenseSkillIDList"] = [95]
        out = self.h.move_skills(self.ident, self.skills, {"defense": {"motion": "Guard", "coins": [4]}})
        self.assertEqual(out[95]["skillData"][0]["skillMotion"], "Guard")

    def test_moves_can_rewrite_the_guard(self):
        self.ident["defenseSkillIDList"] = [95]
        out = self.h.move_skills(self.ident, self.skills, {"defense": {"defaultValue": 8, "coins": [4]}})
        d = out[95]["skillData"][0]
        self.assertEqual((d["defType"], d["defaultValue"], [c["scale"] for c in d["coinList"]]), ("GUARD", 8, [4]))

    def test_moves_keep_the_identitys_coin_count(self):
        # each coin of a skill is a hit in the identity's own animation: a different count stalls it
        with self.assertRaises(ValueError) as e:
            self.h.move_skills(self.ident, self.skills, {"3": {"coins": [5, 5]}})     # skill 3 has one coin
        self.assertIn("coin", str(e.exception))
        self.assertEqual(len(self.h.move_skills(self.ident, self.skills, {"3": {"coins": [9]}})[3]["skillData"][0]["coinList"]), 1)

    def test_a_move_on_a_motion_of_its_bodys_making_takes_any_coin_count(self):
        # Roland: his body's S3 swings through nine weapons, a timeline a coin - Furioso is nine coins
        out = self.h.move_skills(self.ident, self.skills, {"3": {"motion": "S3", "coins": [5] * 9, "super": [9]}})
        d = out[3]["skillData"][0]
        self.assertEqual(d["skillMotion"], "S3")
        self.assertEqual([c["actionIndex"] for c in d["coinList"]], list(range(1, 10)))     # coin n, timeline n
        self.assertEqual([c.get("color") for c in d["coinList"]], [None] * 8 + ["GREY"])     # the last unbreakable
        self.assertEqual(d["coinList"][8]["abilityScriptList"][0]["scriptName"], "SuperCoin")
        with self.assertRaises(ValueError):
            self.h.move_skills(self.ident, self.skills, {"3": {"motion": "S3; drop", "coins": [5, 5]}})

    def test_skills_past_three_and_chains_that_end_in_one(self):
        # friend, 11-25: Roland with "many many skills not just skills up to 3", "every long chain of
        # skills will eventually end with furioso" - hidden skills of his own, cards that turn into
        # the next on a stack count (the game's own ChangeSkillOnBeforeTurnViaBuffCheck)
        skin = {"identity": 10151, "moves": {"1": {}, "4": {}, "5": {"copy": "2"}}}
        got = self.h.extra_skills(skin, self.ident, set())
        self.assertEqual(got, [(4, 1, 1015124), (5, 2, 1015125)])
        with self.assertRaises(ValueError):                     # a gap in the numbers
            self.h.extra_skills({"identity": 10151, "moves": {"5": {}}}, self.ident, set())
        with self.assertRaises(ValueError):                     # an id the game has
            self.h.extra_skills(skin, self.ident, {1015124})
        with self.assertRaises(ValueError):                     # a copy of nothing
            self.h.extra_skills({"identity": 10151, "moves": {"4": {"copy": "9"}}}, self.ident, set())
        # friend, 12-16: Furioso "based off of" Rien's 9-coin special, a skill his record leaves out
        own = {1011505: 1015105}
        self.assertEqual(self.h.extra_skills({"identity": 10151, "moves": {"4": {"copy": 1011505}}}, self.ident, set(), own),
                         [(4, 1015105, 1015124)])
        for bad in (1011509, True):
            with self.assertRaises(ValueError):
                self.h.extra_skills({"identity": 10151, "moves": {"4": {"copy": bad}}}, self.ident, set(), own)
        ident = dict(self.ident, attributeList=self.ident["attributeList"] + [{"skillId": 4, "number": 0}])
        self.skills[4] = dict(self.skills[1], id=4)
        out = self.h.move_skills(ident, self.skills, {
            "1": {"coins": [5], "becomes": {"skill": "4", "buff": "StackRienSpecialSkill", "stack": 2},
                  "onUse": {"buffKeyword": "StackRienSpecialSkill", "stack": 1, "activeRound": 0}},
            "4": {"coins": [9], "clears": ["StackRienSpecialSkill"]}})
        s1 = out[1]["skillData"][0]["abilityScriptList"]
        self.assertEqual([a["scriptName"] for a in s1], ["GiveBuffOnUse", "ChangeSkillOnBeforeTurnViaBuffCheck"])
        self.assertEqual((s1[1]["value"], s1[1]["buffData"]["buffKeyword"], s1[1]["buffData"]["stack"],
                          s1[1]["buffData"]["buffOwner"]), (4, "StackRienSpecialSkill", 2, "Self"))
        s4 = out[4]["skillData"][0]["abilityScriptList"]
        self.assertEqual(s4, [{"scriptName": "ForceToDestroyBuffOnEndSkill",
                               "buffData": {"buffKeyword": "StackRienSpecialSkill", "target": "Self"}}])
        self.assertIn("Lose all [StackRienSpecialSkill]", self.h.describe_move({"coins": [9], "clears": ["StackRienSpecialSkill"]})[0])
        for bad in ({"skill": "1", "buff": "X", "stack": 1}, {"skill": "7", "buff": "X"}, {"skill": "4", "stack": 1}):
            with self.assertRaises(ValueError):                 # itself, a skill it lacks, no buff
                self.h.move_skills(ident, self.skills, {"1": {"coins": [5], "becomes": bad}})

    def test_roland_fills_every_slot_with_a_workshop_and_furioso(self):
        # friend, 11-25: "start of with the most skills you can have to use in 1 turn each one being a
        # workshop weapon and the last skill is furiso with wrath res ... lust, gloom, wrath"
        from limbus_skins.build import catalog
        s = catalog()["black-silence-elite-redux"]
        mv = s["moves"]
        self.assertEqual(sorted(int(n) for n in mv if n.isdigit()), list(range(1, 11)))
        dealt = sorted(n for n, m in mv.items() if m.get("dealt"))
        self.assertEqual({mv[n]["dealt"] for n in dealt}, {1})               # one of each: the deck is the hand
        self.assertIn("10", dealt)                                            # Furioso every turn
        slots = [b["buff"] for lv in s["record"]["initBuffList"] for b in lv["list"]]
        self.assertEqual(len(dealt), len(slots) + 1)                          # a slot for every card
        hidden = {n for n in mv if n.isdigit() and not mv[n].get("dealt")}
        self.assertEqual(hidden, {m["becomes"]["skill"] for m in mv.values() if m.get("becomes")})   # each reached
        self.assertEqual(mv["10"]["attributeType"], "CRIMSON")               # Wrath
        self.assertEqual({m["attributeType"] for n, m in mv.items() if n.isdigit()}, {"SCARLET", "AZURE", "CRIMSON"})
        self.assertEqual({mv[n]["motion"] for n in map(str, range(1, 10))},
                         {"S1", "S2", "S3", "S4", "S5", "S6", "S7", "S8", "S9"})   # each workshop its own weapon
        self.assertEqual(len(s["mod"]["icons"]), 11)                          # ten skills and the guard

    def test_a_deck_of_ones(self):
        rec = {"attributeList": [{"skillId": 1, "number": 3}, {"skillId": 2, "number": 2}, {"skillId": 3, "number": 1},
                                 {"skillId": 4, "number": 0}]}
        self.h.deal(rec, {"1": {"dealt": 1}, "2": {"dealt": 1}, "3": {"dealt": 0}, "4": {"dealt": 1}, "defense": {}})
        self.assertEqual([a["number"] for a in rec["attributeList"]], [1, 1, 0, 1])
        for bad in ({"5": {"dealt": 1}}, {"1": {"dealt": 10}}, {"1": {"dealt": "1"}}):
            with self.assertRaises(ValueError):
                self.h.deal(rec, bad)
        with self.assertRaises(ValueError):                                   # an empty deck
            self.h.deal(rec, {"1": {"dealt": 0}, "2": {"dealt": 0}, "4": {"dealt": 0}})

    def test_coin_lines_are_counted_on_the_moved_skill(self):
        # Roland's Allas..Old Boys: a two-coin skill of Rien's moved to four coins takes four coin lines
        moves = {"3": {"motion": "S3", "coins": [5] * 4}}
        moved = self.h.move_skills(self.ident, self.skills, moves)
        texts = {"3": {"name": "Allas, Wheels, Zelkova, Old Boys", "coins": ["Allas", "Wheels", "Zelkova", "Old Boys"]}}
        out = self.h.skill_texts(self.ident, {**self.skills, **moved}, texts, moves)
        self.assertEqual(out[3]["coins"], ["Allas", "Wheels", "Zelkova", "Old Boys"])
        with self.assertRaises(ValueError):                 # counted on the skill as it was: refused
            self.h.skill_texts(self.ident, self.skills, texts, moves)
        import inspect
        from limbus_skins import build
        self.assertNotIn("skill_texts(ident, skills, mine", inspect.getsource(build))   # the build counts the moved one

    def test_many_effects_on_use_and_on_hit(self):
        self.skills[2]["skillData"][0]["coinList"] = [{"scale": 1}] * 2
        moves = {"2": {"coins": [7, 7], "onUse": [{"buffKeyword": "Agility", "stack": 2, "activeRound": 1},
                                                  {"buffKeyword": "Breath", "stack": 0, "turn": 2, "activeRound": 0}],
                       "onHit": [{"buffKeyword": "Burst", "stack": 2}, {"buffKeyword": "Vibration", "stack": 1, "coins": [2]}]}}
        d = self.h.move_skills(self.ident, self.skills, moves)[2]["skillData"][0]
        self.assertEqual([tuple(a["buffData"][k] for k in ("buffKeyword", "stack", "turn", "activeRound"))
                          for a in d["abilityScriptList"]], [("Agility", 2, 0, 1), ("Breath", 0, 2, 0)])
        self.assertEqual([[a["buffData"]["buffKeyword"] for a in c["abilityScriptList"]] for c in d["coinList"]],
                         [["Burst"], ["Burst", "Vibration"]])

    def test_text_for_a_move_in_the_games_own_words(self):
        m = {"coins": [7, 7], "onUse": [{"buffKeyword": "Agility", "stack": 2, "activeRound": 1},
                                        {"buffKeyword": "Breath", "stack": 0, "turn": 2, "activeRound": 0},
                                        {"buffKeyword": "Breath", "stack": 3, "turn": 1, "target": "EveryAlly", "activeRound": 0}],
             "onHit": [{"buffKeyword": "Burst", "stack": 2}, {"buffKeyword": "Burst", "stack": 0, "turn": 1, "coins": [2]},
                       {"buffKeyword": "Laceration", "stack": 3, "activeRound": 1, "coins": [2]}]}
        desc, coins = self.h.describe_move(m)
        self.assertEqual(desc.splitlines(), ["[WhenUse] Gain 2 [Agility] next turn", "[WhenUse] Gain +2 [Breath] Count",
                                             "[WhenUse] Apply 3 [Breath] and +1 [Breath] Count to all allies"])
        self.assertEqual(coins, ["[OnSucceedAttack] Inflict 2 [Burst]",
                                 "[OnSucceedAttack] Inflict 2 [Burst]\n[OnSucceedAttack] Inflict +1 [Burst] Count\n"
                                 "[OnSucceedAttack] Inflict 3 [Laceration] next turn"])
        self.assertEqual(self.h.describe_move({"coins": [1], "onUse": {"buffKeyword": "Protection", "stack": 2}})[0],
                         "[WhenUse] Gain 2 [Protection] next turn")      # on use, "next turn" unless said otherwise

    def test_moved_skills_get_their_text_unless_the_skin_gives_it(self):
        self.skills[2]["skillData"][0]["coinList"] = [{"scale": 1}] * 2
        moves = {"2": {"coins": [7, 7], "onHit": {"buffKeyword": "Laceration", "stack": 3, "activeRound": 1}}}
        out = self.h.skill_texts(self.ident, self.skills, {"2": {"name": "Level Slash"}}, moves)
        self.assertEqual(out[2], {"name": "Level Slash", "desc": "", "flavor": "",
                                  "coins": ["[OnSucceedAttack] Inflict 3 [Laceration] next turn"] * 2})
        out = self.h.skill_texts(self.ident, self.skills, {}, moves)            # moves alone: their text, the old name
        self.assertNotIn("name", out[2])
        self.assertEqual(len(out[2]["coins"]), 2)
        out = self.h.skill_texts(self.ident, self.skills, {"2": {"coins": ["mine"]}}, moves)
        self.assertEqual(out[2]["coins"], ["mine", ""])

    def test_a_note_goes_before_the_moves_own_lines(self):
        self.skills[2]["skillData"][0]["coinList"] = [{"scale": 1}] * 2
        moves = {"2": {"coins": [7, 7], "onUse": {"buffKeyword": "Agility", "stack": 2}}}
        out = self.h.skill_texts(self.ident, self.skills, {"2": {"name": "The Greenest Hunt", "note": "[WhenUse] Become green"}}, moves)
        self.assertEqual(out[2]["desc"], "[WhenUse] Become green\n[WhenUse] Gain 2 [Agility] next turn")

    def test_huge_base_power_is_fine_but_not_absurd(self):
        self.skills[2]["skillData"][0]["coinList"] = [{"scale": 1}] * 2
        out = self.h.move_skills(self.ident, self.skills, {"2": {"defaultValue": 250, "coins": [30, 30]}})
        self.assertEqual(out[2]["skillData"][0]["defaultValue"], 250)
        with self.assertRaises(ValueError):
            self.h.move_skills(self.ident, self.skills, {"2": {"defaultValue": 5000, "coins": [30, 30]}})

    def test_stats_set_hp_and_speed_at_every_uptie_in_the_records_own_encoding(self):
        rec = {"id": 10701, "hp": {"defaultStat": 78, "incrementByLevel": 2.69},
               "minSpeedList": "[1, 1, 2, 2]", "maxSpeedList": [4, 5, 5, 5]}
        self.h.edit_stats(rec, {"hp": 130, "speed": [5, 9]})
        self.assertEqual(rec["hp"], {"defaultStat": 130, "incrementByLevel": 2.69})
        self.assertEqual(rec["minSpeedList"], "[5, 5, 5, 5]")
        self.assertEqual(rec["maxSpeedList"], [9, 9, 9, 9])
        with self.assertRaises(ValueError):
            self.h.edit_stats(rec, {"speed": [9, 5]})

    def test_a_part_card_picture_fills_the_cards_box_around_its_focus(self):
        from PIL import Image
        from limbus_skins import client
        img = Image.new("RGB", (1000, 563))
        for y in range(563):
            img.paste((0, 0, min(255, y // 2)), (0, y, 1000, y + 1))
        low, mid = client.card_picture(img, 0.68), client.card_picture(img, 0.5)
        self.assertEqual(low.size, client.CARD_SIZE)
        self.assertAlmostEqual(client.CARD_SIZE[0] / client.CARD_SIZE[1], 700 / 210, places=2)
        self.assertGreater(low.getpixel((500, 150))[2], mid.getpixel((500, 150))[2])
        self.assertEqual(client.card_picture(Image.new("RGB", (4000, 300)), 0.2).size, client.CARD_SIZE)

    def test_a_part_card_nobody_drew_locally_comes_from_the_package(self):
        import shutil
        import tempfile
        from importlib import resources
        from pathlib import Path
        from unittest import mock
        from PIL import Image
        from limbus_skins import client
        with tempfile.TemporaryDirectory() as tmp:
            pkg = Path(tmp, "pkg")
            (pkg / "data" / "art" / "partcard").mkdir(parents=True)
            with resources.files("limbus_skins").joinpath("data/skins.json").open("rb") as f:
                (pkg / "data" / "skins.json").write_bytes(f.read())
            Image.new("RGB", (1000, 300), (200, 30, 30)).save(pkg / "data" / "art" / "partcard" / "library.png")
            data = os.path.join(tmp, "data")
            os.makedirs(data)
            with mock.patch.dict(os.environ, {"LIMBUS_SKINS_LOCAL": ""}), \
                    mock.patch("importlib.resources.files", lambda _: pkg):
                got = client.part_cards(data, {"purgatorio"})
            self.assertEqual(list(got), ["2.dxt"])
            self.assertTrue(os.path.isfile(got["2.dxt"]))
            shutil.rmtree(os.path.join(data, "built"))
            os.makedirs(os.path.join(data, "art", "partcard"))
            Image.new("RGB", (1000, 300), (30, 30, 200)).save(os.path.join(data, "art", "partcard", "library.png"))
            with mock.patch.dict(os.environ, {"LIMBUS_SKINS_LOCAL": ""}), \
                    mock.patch("importlib.resources.files", lambda _: pkg):
                own = client.part_cards(data, {"purgatorio"})
            self.assertEqual(list(own), ["2.dxt"])                 # the player's own wins

    def test_every_identity_in_the_package_with_a_pfp_has_its_picture_named(self):
        from limbus_skins import build
        ids = build.catalog()
        for key in ("baral-id", "philip-limbus", "black-silence-elite-redux-v2"):
            with self.subTest(key=key):
                self.assertTrue(ids[key].get("pfp"))

    def test_stats_set_hp_growth_too(self):
        rec = {"id": 10130, "hp": "{'defaultStat': 72, 'incrementByLevel': 2.48}"}
        self.h.edit_stats(rec, {"hp": 3920, "growth": 50})
        self.assertEqual(self.h.lit(rec["hp"]), {"defaultStat": 3920, "incrementByLevel": 50.0})
        for bad in ({"growth": -1}, {"growth": 500}, {"growth": True}, {"growth": "50"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.h.edit_stats(dict(rec), bad)

    def test_roland_of_ruina_and_gebura_twice_the_apocalypse_bird(self):
        from limbus_skins import build, lortext
        skins = build.catalog()
        bird = skins["twilight"]["records"]["enemy"]["98804"]
        bird_hp = lambda lv: bird["hp"]["defaultStat"] + bird["hp"]["incrementByLevel"] * (lv - 1)  # noqa: E731
        bird_max = [m["defaultValue"] + sum(m["coins"]) for n, m in skins["twilight"]["kits"]["98804"]["moves"].items()]
        book = lortext.shipped_book()
        for key in ("roland-ruina", "kali-id"):
            s = skins[key]
            hp = lambda lv: s["stats"]["hp"] + s["stats"]["growth"] * (lv - 1)  # noqa: E731
            for lv in (1, 30, 63, 65):
                self.assertEqual(hp(lv), 2 * bird_hp(lv), key)
            self.assertEqual(s["stats"]["speed"], [2 * bird["minSpeedList"][0], 2 * bird["maxSpeedList"][0]])
            b = self.h.buffs_valid(s["buffs"])
            self.assertFalse(b["balance"])
            if book is None:
                continue
            moves = {n: m for n, m in lortext.resolve_moves(s["moves"], book).items() if n != "defense"}
            top = lambda m: m["defaultValue"] + b["power"] + sum(c + b["coin"] for c in m["coins"])  # noqa: E731
            avg = lambda xs: (sum(xs) / len(xs)) / (sum(bird_max) / len(bird_max))  # noqa: E731
            special = [top(m) for m in moves.values() if m.get("copy") == 1011505]   # Furioso on Rien's special
            mine = [top(m) for m in moves.values() if m.get("copy") != 1011505]
            ratio = avg(mine + special)
            if special:                                     # its nine coins lift the kit past twice; the rest stay as they were
                self.assertTrue(1.8 <= avg(mine) <= 2.1 and all(x > max(mine) for x in special), f"{key}: {avg(mine):.2f}x")
                self.assertGreater(ratio, 2.0, key)
            else:
                self.assertTrue(1.9 <= ratio <= 2.1, f"{key}: {ratio:.2f}x the bird's skills")

    def test_stats_set_resistances_and_defense_keeping_the_rest(self):
        rec = {"id": 10701, "defCorrection": 0, "resistInfo": {"atkResistList": [
            {"type": "SLASH", "value": 2}, {"type": "PENETRATE", "value": 1}, {"type": "HIT", "value": 0.5}],
            "other": 1}}
        self.h.edit_stats(rec, {"resist": {"PENETRATE": 2.0, "HIT": 2.0}, "def": -5})
        self.assertEqual(rec["resistInfo"], {"atkResistList": [
            {"type": "SLASH", "value": 2}, {"type": "PENETRATE", "value": 2.0}, {"type": "HIT", "value": 2.0}],
            "other": 1})
        self.assertEqual(rec["defCorrection"], -5)
        enc = {"resistInfo": '{"atkResistList": [{"type": "SLASH", "value": 1}]}'}
        self.h.edit_stats(enc, {"resist": {"HIT": 1.5}})
        self.assertIsInstance(enc["resistInfo"], str)          # kept in the record's own encoding
        for bad in ({"resist": {"FIRE": 2}}, {"resist": {"HIT": 3}}, {"resist": {}}, {"def": 50}, {"def": 1.5}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.h.edit_stats(dict(rec), bad)

    def test_buffed_identity_held_to_the_games_ranges_then_slightly_over_in_its_own_encoding(self):
        rec = {"id": 10799, "hp": "{'defaultStat': 72, 'incrementByLevel': 2.48}",
               "minSpeedList": "[4, 4, 4, 4]", "maxSpeedList": [6, 7, 8, 8],
               "breakSection": "{'sectionList': [65, 35, 15]}", "defCorrection": 20,
               "resistInfo": {"atkResistList": [{"type": "SLASH", "value": 0.1}, {"type": "HIT", "value": 2}]}}
        self.h.break_identity(rec)
        self.assertEqual(self.h.lit(rec["hp"]), {"defaultStat": 86, "incrementByLevel": 2.98})   # x1.2
        self.assertIsInstance(rec["hp"], str)                 # kept in the record's own encoding
        self.assertEqual(rec["minSpeedList"], "[5, 5, 5, 5]")  # +1
        self.assertEqual(rec["maxSpeedList"], [7, 8, 9, 9])
        self.assertEqual(self.h.lit(rec["breakSection"]), {"sectionList": [65, 35, 15]})   # the game's own
        self.assertEqual(rec["defCorrection"], 4)              # a kit's def 20 held to the range
        self.assertEqual([x["value"] for x in rec["resistInfo"]["atkResistList"]], [0.5, 2.0])
        big = {"hp": {"defaultStat": 5000, "incrementByLevel": 1}, "maxSpeedList": [24]}
        self.h.break_identity(big)
        self.assertEqual(big["hp"]["defaultStat"], 108)        # 9000 HP Roland: 90, then x1.2
        self.assertEqual(big["maxSpeedList"], [9])
        wild = {"hp": {"defaultStat": 5000, "incrementByLevel": 1}, "breakSection": {"sectionList": [65]}}
        self.h.break_identity(wild, {"balance": False, "hp": 10, "stagger": "low"})   # the player's own call
        self.assertEqual(wild["hp"]["defaultStat"], 9999)      # the game's ceiling
        self.assertEqual(wild["breakSection"]["sectionList"], [1])

    def test_buffed_skill_held_to_the_games_ranges_then_plus_power_and_coin(self):
        rec = {"id": 1079901, "skillData": [
            {"gaksungLevel": 1, "defaultValue": 4, "coinList": [{"operatorType": "ADD", "scale": 7},
                                                                {"operatorType": "MUL", "scale": 2}, {"scale": -2}]},
            {"gaksungLevel": 2, "coinList": [{"operatorType": "ADD", "scale": 8}]},
            {"gaksungLevel": 3, "defaultValue": 6}]}
        self.h.break_skill(rec)
        lv = rec["skillData"]
        self.assertEqual([lv[0]["defaultValue"], lv[2]["defaultValue"]], [5, 7])
        self.assertNotIn("defaultValue", lv[1])                 # a level that doesn't set it inherits it
        self.assertEqual([c["scale"] for c in lv[0]["coinList"]], [6, 2, 0])   # 7 held to 5, +1; MUL kept
        self.assertEqual(lv[1]["coinList"][0]["scale"], 6)
        enc = {"skillData": str([{"defaultValue": 1, "coinList": []}])}
        self.h.break_skill(enc)
        self.assertEqual(self.h.lit(enc["skillData"])[0]["defaultValue"], 2)
        many = {"skillData": [{"defaultValue": 99, "coinList": [{"scale": 30} for _ in range(9)]}]}
        self.h.break_skill(many)                                # Roland's 99 with nine coins of 30
        self.assertEqual(many["skillData"][0]["defaultValue"], 7)
        self.assertEqual({c["scale"] for c in many["skillData"][0]["coinList"]}, {3})   # 18 // 9 = 2, +1

    def test_broken_records_only_our_identities_and_only_skills_both_ours_and_theirs(self):
        lists = {"personality": [{"id": 10799, "hp": {"defaultStat": 10, "incrementByLevel": 1},
                                  "attributeList": "[{'skillId': 1079901}, {'skillId': 1010101}]",
                                  "defenseSkillIDList": [1079904]},
                                 {"id": 10101, "hp": {"defaultStat": 10, "incrementByLevel": 1},
                                  "attributeList": [{"skillId": 1010101}]}],
                 "skin": [{"skinId": 10799, "skillDataList": [{"skillId": 1079902}]}],
                 "skill": [{"id": i, "skillData": [{"defaultValue": 1}]}
                           for i in (1079901, 1079902, 1079904, 1010101, 9880101)]}
        ids, skills = self.h.break_records(lists, {10799}, {1079901, 1079902, 1079904, 9880101})
        self.assertEqual(ids, [10799])
        self.assertEqual(skills, [1079901, 1079902, 1079904])   # a fight's enemy skill: ours, not theirs
        power = {r["id"]: r["skillData"][0]["defaultValue"] for r in lists["skill"]}
        self.assertEqual(power[1010101], 1)                     # a stock skill (Yi Sang's too) untouched
        self.assertEqual(power[9880101], 1)
        self.assertEqual(lists["personality"][1]["hp"]["defaultStat"], 10)
        self.assertEqual(lists["personality"][0]["hp"]["defaultStat"], 12)
        per = {"personality": [{"id": 10799, "hp": {"defaultStat": 10, "incrementByLevel": 1}, "attributeList": []}],
               "skin": [], "skill": []}
        self.h.break_records(per, {10799}, set(), dict(self.h.BUFFS, per={10799: {"hp": 3}}))
        self.assertEqual(per["personality"][0]["hp"]["defaultStat"], 30)   # its own buffs over everyone's

    def test_an_identitys_own_buffs_ship_with_it_and_the_players_go_over_them(self):
        from limbus_skins import buffs, build
        saved = {"hp": 2.0, "per": {10152: {"hp": 1.0}, 10799: {"speed": 3}}}
        with mock.patch.object(buffs, "load", return_value=saved):
            b = build.broken_setting()
        self.assertEqual(b["hp"], 2.0)                          # everyone else's: the player's
        self.assertEqual(b["per"][10152]["hp"], 1.0)            # one the player set on him: the player's
        self.assertEqual(b["per"][10152]["power"], 20)          # the rest: as he ships
        self.assertEqual(b["per"][10799], {"speed": 3})
        skill = {"id": 1015203, "skillData": [{"defaultValue": 5, "coinList": [{"operatorType": "ADD", "scale": 4}] * 4}]}
        skill = json.loads(json.dumps(skill))
        self.h.break_skill(skill, dict(b, **b["per"][10152]))
        self.assertEqual(skill["skillData"][0]["defaultValue"], 25)
        self.assertEqual([c["scale"] for c in skill["skillData"][0]["coinList"]], [12] * 4)

    def test_rolands_second_version_is_roland_not_rien(self):
        from limbus_skins import build
        s = build.catalog()["black-silence-elite-redux-v2"]
        self.assertNotIn("fixed_sp", s)
        self.assertIs(s["script"], False)                       # no unit script of Rien's: it says Rien's lines
        self.assertTrue(s["own_skills"])
        self.assertFalse({1011501, 1011502, 1011503, 1011504, 1011505, 1011506, 1011511} & set(s["passives"]["battle"]))
        buffs = {b["buff"] for lvl in s["record"]["initBuffList"] for b in lvl["list"]}
        self.assertFalse({b for b in buffs if "Index" in b and b != "Ryoshu_IndexFightBuff" or "Yisang" in b}, buffs)
        motions = [m["motion"] for k, m in s["moves"].items() if k != "defense"]
        self.assertEqual(len(set(motions)), len(motions))       # each page on its own weapon
        v1 = build.catalog()["black-silence-elite-redux"]
        self.assertEqual(set(s["moves"]), set(v1["moves"]))

    def test_a_boss_copies_a_skill_as_this_build_wrote_it(self):
        plain, moved = {"id": 1, "skillData": [{"defaultValue": 2}]}, {"id": 1, "skillData": [{"defaultValue": 14}]}
        self.assertIs(self.h.as_written(1, {1: plain}, {1: moved}), moved)      # not the kit it began as
        self.assertIs(self.h.as_written(1, {1: plain}, {}), plain)

    def test_a_boss_rewrites_its_own_guard_too(self):
        base = {"id": 10630, "attributeList": [{"skillId": 1063001, "number": 3}, {"skillId": 1063005, "number": 0}], "defenseSkillIDList": [1063004]}
        ids = {1063001: 9881001, 1063004: 9881004, 1063005: 9881005}
        boss = self.h.kit_identity(base, 98810, ids, True)
        self.assertEqual((boss["id"], boss["defenseSkillIDList"]), (98810, [9881004]))
        self.assertEqual([a["skillId"] for a in boss["attributeList"]], [9881001])          # what a card turns into isn't dealt
        self.assertEqual(len(self.h.kit_identity(base, 98810, ids, False)["attributeList"]), 2)
        skills = {i: {"id": i, "skillData": [{"coinList": [{"scale": 1}]}]} for i in ids.values()}
        self.assertEqual(set(self.h.move_skills(boss, skills, {"1": {"coins": [5]}, "defense": {"coins": [5]}})), {9881001, 9881004})

    def test_a_move_may_strike_several_targets(self):
        skills = {1: {"id": 1, "skillData": [{"coinList": [{"scale": 1}], "targetNum": 1, "defaultValue": 1}]}}
        who = {"attributeList": [{"skillId": 1}], "defenseSkillIDList": []}
        got = self.h.move_skills(who, skills, {"1": {"coins": [5], "weight": 7, "super": True}})[1]["skillData"][0]
        self.assertEqual((got["targetNum"], got["coinList"][0]["grade"]), (7, 2))
        self.assertEqual(self.h.move_skills(who, skills, {"1": {"coins": [5]}})[1]["skillData"][0]["targetNum"], 1)
        for bad in (0, 10, "3", True):
            with self.assertRaises(ValueError):
                self.h.move_skills(who, skills, {"1": {"coins": [5], "weight": bad}})

    def test_a_move_on_a_random_area_skill_keeps_its_random_targets(self):
        # Rien's special strikes at random among its targets through the game's own script; the
        # copy keeps it, and leaves the clash timeline of Rien's body behind for the body's own motion
        rien = {"coinList": [{"scale": 3}] * 9, "targetNum": 7, "isRandomAreaAttack": True, "specialDuelIndex": 5,
                "abilityScriptList": [{"scriptName": "DealRandomTargetAmongTargetsMTFirst"}, {"scriptName": "WeaponFor1011505"}]}
        skills = {1: {"id": 1, "skillData": [rien]}, 2: {"id": 2, "skillData": [dict(rien, isRandomAreaAttack=False)]}}
        who = {"attributeList": [{"skillId": 1}, {"skillId": 2}], "defenseSkillIDList": []}
        got = self.h.move_skills(who, skills, {"1": {"motion": "S11", "coins": [2] * 8 + [3], "weight": 9, "super": True,
                                                     "onUse": {"buffKeyword": "BlackNightmare", "stack": 1}},
                                               "2": {"coins": [2] * 9}})
        d = got[1]["skillData"][0]
        self.assertEqual((d["targetNum"], d["isRandomAreaAttack"], d["specialDuelIndex"]), (9, True, 0))
        self.assertEqual([a["scriptName"] for a in d["abilityScriptList"]], ["DealRandomTargetAmongTargetsMTFirst", "GiveBuffOnUse"])
        self.assertEqual(got[2]["skillData"][0]["abilityScriptList"], [])          # a skill that strikes them all
        one = self.h.move_skills(who, skills, {"1": {"coins": [2] * 9, "weight": 1}})[1]["skillData"][0]
        self.assertEqual(one["abilityScriptList"], [])                              # one target: nothing to pick among

    def test_ayins_phases_go_by_their_own_names_and_stand_equally_tall(self):
        # friend, 12-16: "rename "whitenight" id to adam and the dreaming current to abram"; "keep all
        # of them at the same same height for all of them"
        from limbus_skins.build import catalog
        c = catalog()
        self.assertEqual([(c[k]["name"], c[k]["game_title"]) for k in ("ayin-adam", "ayin-abram")], [("Adam", "Adam"), ("Abram", "Abram")])
        specs = [c[k]["lor"] for k in ("ayin-id", "ayin-abram", "ayin-x", "ayin-adam", "ayin-realized")]
        specs += [b["lor"] for k, b in c["ayin"]["bodies"].items() if k.startswith("9882")]
        self.assertEqual(len(specs), 10)
        # each drawing's whole figure (halo, wings, cross) over the person in it, feet to hair (Default pose, px)
        person = {"ayin-player": (514, 514), "ayin-1": (523, 523), "ayin-2": (525, 519), "ayin-3": (529, 529),
                  "ayin-4": (629, 530), "ayin-5": (628, 493)}
        for spec in specs:
            self.assertNotIn("scale", spec)                 # a height of their own, not their donor's times something
            fig, body = person[spec["prefab"]]
            self.assertEqual(spec["measure"], "figure")
            self.assertAlmostEqual(spec["stands"] * body / fig, 4.3, delta=0.02, msg=spec["prefab"])

    def test_roland_of_ruinas_furioso_is_riens_special_at_full_weight(self):
        # friend, 12-16: "furioso is a 9 coin skill max attacl weight and is based of off riensang";
        # "the rien sang based id is to be the regular roland of library of ruina not v1"
        from limbus_skins.build import catalog
        c = catalog()
        f = c["roland-ruina"]["moves"]["5"]
        self.assertEqual((f["copy"], f["weight"], len(f["coins"]), f["motion"], f["super"]), (1011505, 9, 9, "S6", True))
        v1 = c["black-silence-elite-redux"]["moves"]["10"]
        self.assertEqual((v1["copy"], "weight" in v1, v1["motion"]), ("3", False, "S11"))   # v1 as it was

    def test_a_body_made_from_a_mod_where_the_player_has_it(self):
        from limbus_skins import build
        s = dict(build.catalog()["roland-ruina"], mod_if={"folder": "black-silence-elite-redux-v2",
                                                          "body": "10115_YiSang_Index_FatherAppearance"})
        self.assertNotIn("mod_if", build.catalog()["roland-ruina"])            # his own Ruina body, Furioso and all
        self.assertEqual(build.lacking({"roland-ruina": s}, "/nowhere"), {})    # without the mod: still there
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"LIMBUS_SKINS_MODS": tmp}), \
                mock.patch.object(build, "SHIPPED_MODS", os.path.join(tmp, "shipped")):
            self.assertFalse(build.mod_here(s["mod_if"], tmp))
            at = os.path.join(tmp, s["mod_if"]["folder"], "files", "a", "b")
            os.makedirs(at)
            open(os.path.join(at, "__data"), "w").close()
            self.assertTrue(build.mod_here(s["mod_if"], tmp))

    def test_a_mod_shipped_with_its_makers_leave_stands_in_for_the_players_own(self):
        from limbus_skins import build
        c = build.catalog()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"LIMBUS_SKINS_MODS": os.path.join(tmp, "mods")}), \
                mock.patch.object(build, "SHIPPED_MODS", os.path.join(tmp, "shipped")):
            want = {"black-silence-elite-redux-v2": "black-silence-elite-redux-v2", "roland-elite-redux-v2": "black-silence-elite-redux-v2"}
            self.assertEqual(build.lacking({k: c[k] for k in want}, tmp), want)
            for d in ("black-silence-elite-redux-v2/files/a/b", "roland-black-silence-elite-redux/voices"):
                os.makedirs(os.path.join(tmp, "shipped", d))
            open(os.path.join(tmp, "shipped", "black-silence-elite-redux-v2/files/a/b/__data"), "w").close()
            open(os.path.join(tmp, "shipped", "roland-black-silence-elite-redux/voices/voices.json"), "w").close()
            self.assertEqual(build.lacking({k: c[k] for k in want}, tmp), {})
            self.assertEqual(build.mod_root(os.path.join(tmp, "mods"), "black-silence-elite-redux-v2"),
                             os.path.join(tmp, "shipped", "black-silence-elite-redux-v2"))
            os.makedirs(os.path.join(tmp, "mods", "black-silence-elite-redux-v2"))      # the player's own comes first
            self.assertEqual(build.mod_root(os.path.join(tmp, "mods"), "black-silence-elite-redux-v2"),
                             os.path.join(tmp, "mods", "black-silence-elite-redux-v2"))

    def test_the_black_silence_rolands_have_the_voice_and_roland_of_ruina_none(self):
        from limbus_skins import build
        c = build.catalog()
        self.assertEqual({c[k].get("voices") for k in ("black-silence-elite-redux", "black-silence-elite-redux-v2",
                                                         "roland-elite-redux-v1", "roland-elite-redux-v2")},
                         {"roland-black-silence-elite-redux"})
        self.assertNotIn("voices", c["roland-ruina"])
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(build, "SHIPPED_MODS", os.path.join(tmp, "shipped")):   # nor Yi Sang's lines
            self.assertTrue(build.silences_donor(c["roland-ruina"], tmp))
            self.assertFalse(build.silences_donor(c["black-silence-elite-redux"], tmp))     # without the mod: its donor's
            self.assertFalse(build.silences_donor(c["argalia-ruina"], tmp))

    def test_moved_coins_keep_the_hosts_animation_cues(self):
        self.skills[2]["skillData"][0]["coinList"] = [{"scale": 1, "actionIndex": 1, "color": "x", "grade": 2},
                                                      {"scale": 1, "actionIndex": 2}, {"scale": 1}]
        self.skills[2]["skillData"][1]["coinList"] = [{"scale": 2, "actionIndex": 1}, {"scale": 2, "actionIndex": 2},
                                                      {"scale": 2, "actionIndex": 3, "cutsceneStart": True}]
        out = self.h.move_skills(self.ident, self.skills, {"2": {"coins": [5, 5, 4]}})
        coins = out[2]["skillData"][0]["coinList"]
        self.assertEqual([c.get("actionIndex") for c in coins], [1, 2, 3])     # the last uptie's, where it has more
        self.assertTrue(coins[2]["cutsceneStart"])
        self.assertNotIn("color", coins[0])                                    # not the host's coin mechanics
        self.assertNotIn("grade", coins[0])
        self.assertEqual([c["scale"] for c in coins], [5, 5, 4])

    def test_an_effect_can_go_on_chosen_coins_only(self):
        self.skills[2]["skillData"][0]["coinList"] = [{"scale": 1}] * 3
        out = self.h.move_skills(self.ident, self.skills, {"2": {"coins": [5, 5, 4],
                                 "onHit": {"buffKeyword": "Laceration", "stack": 5, "turn": 2, "coins": [1]}}})
        hits = [len(c["abilityScriptList"]) for c in out[2]["skillData"][0]["coinList"]]
        self.assertEqual(hits, [1, 0, 0])                     # one die, one Bleed - not three
        self.assertNotIn("coins", out[2]["skillData"][0]["coinList"][0]["abilityScriptList"][0]["buffData"])

    def test_texts_are_keyed_by_skill_id_with_every_old_line_blanked(self):
        self.ident["defenseSkillIDList"] = [95]
        self.skills[95]["skillData"][0]["coinList"] = [{"scale": 1}] * 2
        texts = {"1": {"name": "Level Slash", "coins": ["[OnSucceedAttack] Inflict 3 [Laceration]"]},
                 "defense": {"name": "Counter", "flavor": "Slash 4-8"}}
        out = self.h.skill_texts(self.ident, self.skills, texts)
        self.assertEqual(out[1], {"name": "Level Slash", "desc": "", "flavor": "",
                                  "coins": ["[OnSucceedAttack] Inflict 3 [Laceration]"]})
        self.assertEqual(out[95], {"name": "Counter", "desc": "", "flavor": "Slash 4-8", "coins": ["", ""]})

    def test_a_kept_text_renames_and_leaves_what_the_skill_does_in_the_games_words(self):
        # Roland on Rien Yi Sang: Ruina's names and flavour, Rien's own descriptions and coin lines
        texts = {"1": {"name": "Zelkova Workshop", "flavor": "Slash 4-8, Blunt 3-8", "keep": True}}
        out = self.h.skill_texts(self.ident, self.skills, texts)
        self.assertEqual(out[1], {"name": "Zelkova Workshop", "flavor": "Slash 4-8, Blunt 3-8"})

    def test_passives_replace_every_uptie_level(self):
        rec = {"personalityID": 10410,
               "battlePassiveList": [{"level": 1, "passiveIDList": [1041002]}, {"level": 2, "passiveIDList": [1041002, 1041001]}],
               "supporterPassiveList": [{"level": 1, "passiveIDList": [1041021]}]}
        out = self.h.swap_passives(rec, [1090101, 1090601], [1090621])
        self.assertEqual(out["battlePassiveList"], [{"level": 1, "passiveIDList": [1090101, 1090601]},
                                                    {"level": 2, "passiveIDList": [1090101, 1090601]}])
        self.assertEqual(out["supporterPassiveList"], [{"level": 1, "passiveIDList": [1090621]}])
        self.assertEqual(rec["battlePassiveList"][0]["passiveIDList"], [1041002])      # the input stays as it was

    def test_moves_refuse_odd_values(self):
        for bad in ({"atkType": "KICK"}, {"attributeType": "PLAID"}, {"coins": []}, {"coins": [99] * 9}):
            with self.assertRaises(ValueError):
                self.h.move_skills(self.ident, self.skills, {"1": dict({"coins": [4]}, **bad)})

    def test_helper_kit_drops_story_skills_and_keeps_a_guard(self):
        story = lambda i, name, motion="S5": {"id": i, "skillTier": 3, "skillData": [  # noqa: E731
            {"skillMotion": motion, "coinList": [{"scale": 1, "abilityScriptList": [{"scriptName": name}]}]}]}
        self.skills[96] = story(96, "DoNotEndGameUntilReturnFromLivingSpecimen")
        self.skills[97] = story(97, "CreateMangWithSkillPowerAdderOnUse_5_1")
        self.skills[98] = {"id": 98, "skillTier": 1, "skillData": [{"defType": "EVADE", "skillMotion": "Default"}]}
        self.ident["defenseSkillIDList"] = [95, 98]           # 95 moves as S4, which the helper's body lacks
        helper = {"id": 400013, "attributeList": [{"skillId": i, "number": 1} for i in (91, 96, 97)]}
        attrs, guard, dropped = self.h.helper_kit(self.ident, helper, self.skills)
        self.assertEqual([a["skillId"] for a in attrs], [91])
        self.assertEqual(guard, [98])
        self.assertEqual([d[0] for d in dropped], [96, 97])
        attrs, _, _ = self.h.helper_kit(self.ident, helper, self.skills, script=True)   # its battle script comes along
        self.assertEqual([a["skillId"] for a in attrs], [91, 97])
        helper["defenseSkillIDList"] = [95]
        self.assertEqual(self.h.helper_kit(self.ident, helper, self.skills)[1], [95])  # its own guard wins
        with self.assertRaises(ValueError):
            self.h.helper_kit(self.ident, {"id": 1, "attributeList": [{"skillId": 96}]}, self.skills)
        unit = {"id": 2, "attributeList": [{"skillId": 96}, {"skillId": 92}]}      # boss forms skip them too
        self.assertEqual(self.h.boss_moveset(self.ident, unit, self.skills, {"Default", "S4", "S5", "S9"})[0],
                         [{"skillId": 92, "number": 3}])

    def test_helper_kit_leaves_out_what_the_helpers_body_cant_play(self):
        # Pwie: the Little Buffe has S1-S4; its story script plays S5-S7 on another body
        self.skills[93] = {"id": 93, "skillTier": 1, "skillData": [{"skillMotion": "S7"}]}
        self.skills[98] = {"id": 98, "skillTier": 1, "skillData": [{"defType": "EVADE", "skillMotion": "Default"}]}
        self.ident["defenseSkillIDList"] = [95, 98]
        helper = {"id": 400041, "attributeList": [{"skillId": 91, "number": 1}, {"skillId": 93, "number": 0}]}
        motions = {"Default", "Guard", "S1", "S2", "S3", "S4", "S9"}
        attrs, guard, dropped = self.h.helper_kit(self.ident, helper, self.skills, motions=motions)
        self.assertEqual([a["skillId"] for a in attrs], [91])
        self.assertEqual(dropped, [(93, "its body has no S7 motion")])
        self.assertEqual(guard, [95, 98])                   # the identity's own, both playable (S4, Default)
        with self.assertRaises(ValueError):                 # nothing to defend with that it can play
            self.h.helper_kit(dict(self.ident, defenseSkillIDList=[]), helper, self.skills, motions=motions)

    def _moves(self):
        """The boss's attacks, each with a move of its own (setUp gives them all S9)."""
        for i, m in ((91, "S7"), (92, "S8"), (93, "S9"), (94, "S9")):
            self.skills[i]["skillData"][0]["skillMotion"] = m

    def test_a_boss_with_one_move_still_deals_every_tier(self):
        # Rien: every attack he has plays S1 - two coins, three, four; one per move would leave one
        unit = {"id": 1347, "attributeList": [{"skillId": i} for i in (95, 92, 94, 93, 91)]}
        attrs, _ = self.h.boss_moveset(self.ident, unit, self.skills, {"S4", "S9"})
        self.assertEqual(attrs, [{"skillId": 92, "number": 3}, {"skillId": 93, "number": 2},
                                 {"skillId": 91, "number": 1}])               # 94: tier 1 is dealt already

    def test_a_boss_form_deals_the_attacks_its_skin_picks(self):
        # Roland on Index Father's body: every attack plays S1, the skin names which three it deals
        unit = {"id": 1348, "attributeList": [{"skillId": i} for i in (95, 92, 94, 93, 91)]}
        attrs, _ = self.h.boss_moveset(self.ident, unit, self.skills, {"S4", "S9"}, pick=[94, 93, 91])
        self.assertEqual(attrs, [{"skillId": 94, "number": 3}, {"skillId": 93, "number": 2},
                                 {"skillId": 91, "number": 1}])
        with self.assertRaises(ValueError):                                    # not one of its attacks
            self.h.boss_moveset(self.ident, unit, self.skills, {"S4", "S9"}, pick=[94, 7])

    def test_dice_coins(self):
        from limbus_skins.lortext import dice_coins as dc
        self.assertEqual(dc([(5, 9, "Atk", "Slash"), (5, 9, "Atk", "Slash")]), (5, [2, 2], "SLASH"))       # Durandal
        self.assertEqual(dc([(20, 39, "Atk", "Slash")]), (20, [19], "SLASH"))                             # Furioso
        self.assertEqual(dc([(3, 7, "Atk", "Penetrate")] * 3), (3, [1, 1, 2], "PENETRATE"))               # Ranga
        self.assertEqual(dc([(4, 8, "Atk", "Penetrate"), (5, 8, "Atk", "Penetrate"), (7, 12, "Atk", "Hit")]),
                         (4, [2, 3, 3], "PENETRATE"))                                                     # Atelier Logic
        self.assertEqual(dc([(20, 39, "Atk", "Slash")], 9), (20, [2] * 8 + [3], "SLASH"))  # nine coins, as written
        self.assertEqual(dc([(5, 9, "Def", "Guard")]), (5, [4], None))                     # a block keeps its type
        with self.assertRaises(ValueError):
            dc([])

    def test_a_boss_form_takes_the_bosss_whole_moveset(self):
        # the boss's own body plays its own moves: every attack it has, one per move, dealt as an
        # identity's deck is (tier 1 three times, tier 2 twice, tier 3 once), and its own guard
        self._moves()
        self.ident["defenseSkillIDList"] = [4]
        self.skills[4] = {"id": 4, "skillTier": 1, "skillData": [{"defType": "GUARD", "skillMotion": "Default"}]}
        attrs, guard = self.h.boss_moveset(self.ident, self.unit, self.skills, {"Default", "S4", "S7", "S8", "S9"})
        self.assertEqual(attrs, [{"skillId": 91, "number": 1}, {"skillId": 92, "number": 3},
                                 {"skillId": 93, "number": 2}])               # 94 is 93's move again
        self.assertEqual(guard, [95])                                          # under the boss's own ids
        self.assertEqual(self.skills[92]["skillData"][0]["defaultValue"], 92)  # its records as they are

    def test_a_boss_form_leaves_out_moves_its_body_cant_play(self):
        self._moves()
        attrs, _ = self.h.boss_moveset(self.ident, self.unit, self.skills, {"S4", "S7", "S9"})
        self.assertEqual([a["skillId"] for a in attrs], [91, 93, 94])        # 92 (S8) can't: 94 deals tier 1

    def test_a_boss_form_falls_back_to_a_counter_then_the_identitys_own_guard(self):
        self.ident["defenseSkillIDList"] = [4]
        self.skills[4] = {"id": 4, "skillTier": 1, "skillData": [{"defType": "GUARD", "skillMotion": "Default"}]}
        self.skills[96] = {"id": 96, "skillTier": 1, "skillData": [{"defType": "COUNTER", "skillMotion": "S5"}]}
        unit = {"id": 1327, "attributeList": [{"skillId": i} for i in (91, 92, 93, 96)]}
        self.assertEqual(self.h.boss_moveset(self.ident, unit, self.skills, {"Default", "S5", "S9"})[1], [96])  # Matthias
        self.assertEqual(self.h.boss_moveset(self.ident, unit, self.skills, {"Default", "S9"})[1], [4])   # own guard

    def test_a_boss_form_refuses_what_its_body_cant_play(self):
        with self.assertRaises(ValueError):                                    # no attack it has a move for
            self.h.boss_moveset(self.ident, self.unit, self.skills, {"Default"})
        self.ident["defenseSkillIDList"] = [4]
        self.skills[4] = {"id": 4, "skillTier": 1, "skillData": [{"defType": "GUARD", "skillMotion": "S7"}]}
        with self.assertRaises(ValueError):                                    # no guard it can play either
            self.h.boss_moveset(self.ident, {"id": 1, "attributeList": [{"skillId": 91}]}, self.skills, {"S9"})
        with self.assertRaises(ValueError):                                    # the identity's battle script
            self.h.boss_moveset(dict(self.ident, unitScriptID=11115), self.unit, self.skills, {"S4", "S9"})
        self.ident["attributeList"].append({"skillId": 4, "number": 0})       # a skill only a passive uses
        with self.assertRaises(ValueError):
            self.h.boss_moveset(self.ident, self.unit, self.skills, {"S4", "S9"})

    def test_body_motions_are_the_games_motion_names(self):
        self.assertEqual(repaint.motion_names([4, 0, 2, 3, 5, 7, 12, 17, 18, 1, 99]),
                         {"Damaged", "Default", "Evade", "Guard", "Move", "S1", "S6", "Parrying", "Idle", "Dead"})

    def test_pick_unit_prefers_most_attacks_or_the_named_one(self):
        recs = [{"id": 5, "attributeList": [{"skillId": 91}]}, self.unit]
        self.assertEqual(self.h.pick_unit(recs, self.skills)["id"], 81912)
        weak = {"id": 6, "attributeList": [{"skillId": i} for i in (91, 92, 93, 94)]}
        self.skills[99] = {"id": 99, "skillTier": 1, "skillData": [{"defaultValue": 1, "coinList": [{"scale": 1}]}]}
        weak2 = {"id": 7, "attributeList": [{"skillId": 99}] * 4}
        self.assertEqual(self.h.pick_unit([weak2, weak], self.skills)["id"], 6)   # same count: strongest
        self.assertEqual(self.h.pick_unit(recs, self.skills, want=5)["id"], 5)


class Identities(unittest.TestCase):
    def setUp(self):
        from limbus_skins import helpers
        self.h = helpers

    def test_new_identity_clones_base_with_new_id(self):
        base = {"id": 10710, "characterId": 7, "appearance": "10710_X", "attributeList": [{"skillId": 1071001}]}
        rec = self.h.clone_record("personality", base, 10710, 10799)
        self.assertEqual(rec, dict(base, id=10799))
        self.assertEqual(base["id"], 10710)                                  # the base stays as it was
        self.assertIsNone(self.h.clone_record("personality", {"id": 10701}, 10710, 10799))

    def test_a_clone_in_another_sinners_slot_is_that_sinners(self):
        base = {"id": 10512, "characterId": 5, "appearance": "10512_X"}
        rec = self.h.clone_record("personality", base, 10512, 10151)
        self.assertEqual((rec["id"], rec["characterId"]), (10151, 1))       # Meursault's kit, Yi Sang's slot
        self.assertEqual(self.h.clone_record("personality", dict(base, id=11201, characterId=12), 11201, 11250)["characterId"], 12)

    def test_clones_follow_every_table_keyed_by_the_identity(self):
        c = self.h.clone_record
        self.assertEqual(c("skin", {"skinId": 10710, "rank": 1}, 10710, 10799)["skinId"], 10799)
        self.assertEqual(c("personality-passive", {"personalityID": 10710}, 10710, 10799)["personalityID"], 10799)
        self.assertEqual(c("personality-voice", {"personalityId": 10710}, 10710, 10799)["personalityId"], 10799)
        self.assertEqual(c("illust-pivots-unitinfo", {"id": "10710_normal"}, 10710, 10799)["id"], "10799_normal")
        self.assertIsNone(c("illust-pivots-unitinfo", {"id": "107100_normal"}, 10710, 10799))
        thumb = c("personality-cg-thumbnail", {"personalityId": 10710, "folderName": ""}, 10710, 10799)
        self.assertEqual((thumb["personalityId"], thumb["folderName"]), (10799, "10710"))   # the base's art
        self.assertIsNone(c("gacha", {"id": 10710}, 10710, 10799))           # not an identity table

    def test_add_clones_appends_copies_of_the_records_as_they_are_now(self):
        lst = [{"id": 10710, "appearance": "400012_VergiliusAppearance"}, {"id": 10701}]
        out = self.h.add_clones("personality", lst, {10799: 10710})
        self.assertEqual([x["id"] for x in out], [10710, 10701, 10799])
        self.assertEqual(out[2]["appearance"], "400012_VergiliusAppearance")   # after a helper swap: the kit too

    def test_a_clone_shows_the_card_of_its_folder_identity(self):
        thumbs = [{"personalityId": 10911, "folderName": "", "isNormalReady": True}, {"personalityId": 10508, "folderName": ""}]
        out = self.h.add_clones("personality-cg-thumbnail", thumbs, {10999: 10917, 10599: 10508}, {10999: 10911})
        got = {r["personalityId"]: r["folderName"] for r in out}
        self.assertEqual(got, {10911: "", 10508: "", 10999: "10911", 10599: "10508"})   # 10917 has none: 10911's
        self.assertTrue(next(r for r in out if r["personalityId"] == 10999)["isNormalReady"])

    def test_an_ally_is_a_boss_form_on_a_new_id(self):
        from limbus_skins.build import boss_form, catalog
        skins = catalog()
        # friend, 11-25: "ahab gassharpoon ... not base ahab the effloresced ego" - her awakened boss body
        for key, new, base, unit in (("dulcinea-id", 10999, 10917, 8381), ("distorted-kim-id", 10599, 10508, 8153),
                                     ("ahab-gasharpoon-id", 10899, 10808, 8106)):
            s = skins[key]
            self.assertTrue(boss_form(key, s), key)
            self.assertEqual((s["kind"], s["identity"], s["base"], s["unit"]), ("identity", new, base, unit))
        self.assertFalse(boss_form("vergilius-id", skins["vergilius-id"]))      # wears its base's body
        self.assertEqual(skins["ahab-gasharpoon-id"]["source"], "8106_Ahab_AwakenAppearance")   # not base Ahab's 8105

    def test_new_identity_refuses_taken_or_missing_ids(self):
        self.h.check_new_ids({10710, 10410}, {10799: 10710, 10499: 10410})
        with self.assertRaises(ValueError):
            self.h.check_new_ids({10710, 10799}, {10799: 10710})             # the game has it already
        with self.assertRaises(ValueError):
            self.h.check_new_ids({10410}, {10799: 10710})                    # nothing to clone

    def test_an_identity_is_swapped_in_with_the_shared_static_file(self):
        from limbus_skins.build import built_dirs
        with tempfile.TemporaryDirectory() as data:
            files = os.path.join(data, "built", "helpers", "files")
            os.makedirs(os.path.join(files, "ab", "cd"))
            open(os.path.join(files, "ab", "cd", "__data"), "wb").close()
            with open(os.path.join(data, "built", "helpers", "manifest.json"), "w") as f:
                json.dump({"skins": ["vergilius-id"], "skills": []}, f)
            self.assertEqual(built_dirs(data, ["vergilius-id"]), [("helpers", files)])

    def test_catalog_has_the_identity_kind_and_kali_stays_locked(self):
        from limbus_skins.build import catalog
        skins = catalog()
        self.assertEqual((skins["vergilius-id"]["kind"], skins["vergilius-id"]["identity"], skins["vergilius-id"]["base"]),
                         ("identity", 10799, 10710))
        self.assertEqual(skins["kali-id"]["identity"], 10499)
        self.assertNotIn("unlock", skins["kali-id"])                    # the Black Forest is gone: open from the start


class FakeGame:
    """build() against a stand-in game: identity records, skills, boss units and the bodies that
    carry them - no cache, no UnityPy. Enter it, then call build.build(keys, ...)."""
    SKILLS = {1: {"id": 1, "skillTier": 1, "skillData": [{"skillMotion": "S1", "defType": "ATTACK",
                                                          "coinList": [{"scale": 1}, {"scale": 1}]}]},
              2: {"id": 2, "skillTier": 1, "skillData": [{"skillMotion": "Guard", "defType": "GUARD"}]}}

    def __init__(self, skins, pers, units=None, helpers=None, bodies=None):
        from limbus_skins import build, game, helpers as hp, repaint
        self.written = {}
        ids = {i: {"appearance": r.get("appearance", f"{i}_X")} for i, r in pers.items()}
        bodies = bodies or {}

        def rewrite(path, swaps, skill_swaps=None, clones=None, *a, broken=None, black=(), level=None):
            self.written = {"swaps": swaps, "clones": dict(clones or {}), "skills": dict(skill_swaps or {}),
                            "broken": broken}
            return b"raw", sorted(set(swaps) | set(clones or {})), []
        self.patches = [
            mock.patch.object(build, "catalog", return_value=build.with_allies(skins)),
            mock.patch.object(game, "identities", return_value=(ids, helpers or {})),
            mock.patch.object(game, "boss_data", return_value=(pers, self.SKILLS, units or {})),
            mock.patch.object(game, "body_index", return_value=({b: b for b in bodies}, {b: b for b in bodies})),
            mock.patch.object(game, "unitypy", return_value=mock.Mock(load=lambda p: p)),
            mock.patch.object(repaint, "body_motions", side_effect=lambda env, app: bodies[env]),
            mock.patch.object(game, "find_static", return_value=("static", None)),
            mock.patch.object(hp, "rewrite_static", side_effect=rewrite),
            mock.patch.object(build, "_write", return_value="ab/cd/__data"),
        ]

    def __enter__(self):
        for p in self.patches:
            p.start()
        return self

    def __exit__(self, *exc):
        for p in reversed(self.patches):
            p.stop()


class Allies(unittest.TestCase):
    """An "ally" on a skin: the same character as an identity of its own, equipable beside it."""

    def test_ally_expands(self):
        from limbus_skins.build import boss_form, with_allies
        skins = {"ahab": {"key": "ahab", "kind": "repaint", "identity": 10808, "source": "8105_AhabAppearance",
                          "unit": 8190, "ally": 10898, "title": "Ahab", "unlock": "black-forest", "card": "ahab"},
                 "qoh": {"key": "qoh", "kind": "helper", "identity": 10312, "helper": 400003, "ally": 10398},
                 "rien": {"key": "rien", "kind": "repaint", "identity": 10115, "source": "1347_X", "unit": 1380,
                          "ally": 10198, "ally_unit": 1347, "ally_unlock": "black-forest", "becomes": "Rien"}}
        out = with_allies(skins)
        a = out["ahab-id"]
        self.assertEqual((a["key"], a["kind"], a["identity"], a["of"], a["folder"], a["source"], a["unit"],
                          a["unlock"], a["title"]),
                         ("ahab-id", "identity", 10898, 10808, 10808, "8105_AhabAppearance", 8190,
                          "black-forest", "Ahab - ally"))
        self.assertNotIn("card", a)                  # its folder's card: the skin's own card step draws it
        self.assertNotIn("base", a)                  # chosen at build time (helpers.ally_base)
        self.assertTrue(boss_form("ahab-id", a))
        q = out["qoh-id"]
        self.assertEqual((q["kind"], q["identity"], q["of"], q["helper"], q.get("source")), ("identity", 10398, 10312, 400003, None))
        self.assertNotIn("unlock", q)
        r = out["rien-id"]
        self.assertEqual((r["unit"], r["unlock"]), (1347, "black-forest"))
        self.assertEqual((r["title"], q["title"]), ("Rien - ally", "qoh - ally"))   # the forest's gift list names each
        # its name in the game: the skin's "name", else its "becomes" up to a bracket or a colon
        self.assertEqual((a["name"], r["name"], q["name"]), ("Ahab", "Rien", "Qoh"))
        self.assertEqual(with_allies({"b": {"key": "b", "kind": "repaint", "identity": 11111, "ally": 11198,
                                            "becomes": "the Barber (bloodfiend)"}})["b-id"]["name"], "The Barber")
        # the skin itself stays as it was, one character with its ally: the ally stands for both
        self.assertEqual(out["ahab"], dict(skins["ahab"], dupe_of="ahab-id"))
        with self.assertRaises(ValueError):                                  # a derived key may not hide another skin
            with_allies({"x": {"key": "x", "kind": "repaint", "identity": 10101, "ally": 10199},
                         "x-id": {"key": "x-id", "kind": "identity", "identity": 10198, "base": 10101}})

    def test_ally_base(self):
        from limbus_skins.helpers import ally_base
        pers = {10101: {"id": 10101, "unitScriptID": 5},
                10102: {"id": 10102, "attributeList": "[{'skillId': 1, 'number': 0}]"},     # a hidden skill
                10103: {"id": 10103}, 10104: {"id": 10104}, 10201: {"id": 10201}}
        self.assertEqual(ally_base(pers, 10104), 10104)                      # clean: its own record
        self.assertEqual(ally_base(pers, 10101), 10103)                      # the lowest clean one of that sinner
        with self.assertRaises(ValueError):
            ally_base({10101: {"id": 10101, "unitScriptID": 5}}, 10101)

    def test_ally_missing_unit(self):
        from limbus_skins import build
        skins = {"a": {"key": "a", "kind": "repaint", "identity": 10101, "source": "A_App", "ally": 10198},
                 "b": {"key": "b", "kind": "repaint", "identity": 10102, "source": "Gone_App", "ally": 10197}}
        unit = {"id": 9, "appearance": "A_App", "attributeList": [{"skillId": 1}], "defenseSkillIDList": [2]}
        with tempfile.TemporaryDirectory() as data, \
                FakeGame(skins, {10101: {"id": 10101}, 10102: {"id": 10102}}, {"A_App": [unit]},
                         bodies={"A_App": {"S1", "Guard"}}) as g:
            res = build.build(["a-id", "b-id"], "game", "cache", data, log=lambda *a: None)
            with open(os.path.join(data, "built", "helpers", "manifest.json")) as f:
                man = json.load(f)
        self.assertEqual(res["a-id"][0], True, res)
        self.assertEqual(res["b-id"][0], False)
        self.assertIn("Gone_App", res["b-id"][1])
        self.assertEqual(g.written["clones"], {10198: 10101})               # only the ally that built
        self.assertEqual(g.written["swaps"][10198]["appearance"], "A_App")
        self.assertEqual(man["identities"], [{"id": 10198, "base": 10101, "folder": 10101, "name": "A", "color": "#ffe096"}])

    def test_helper_ally(self):
        from limbus_skins import build
        skins = {"qoh": {"key": "qoh", "kind": "helper", "identity": 10312, "helper": 400003, "ally": 10398,
                         "unlock": "black-forest"}}
        h = {"id": 400003, "appearance": "400003_QueenOfHatred", "attributeList": [{"skillId": 1, "number": 3}],
             "defenseSkillIDList": [2]}
        base = {"id": 10312, "appearance": "10312_X", "attributeList": [{"skillId": 9}]}
        with tempfile.TemporaryDirectory() as data, \
                FakeGame(skins, {10312: base}, helpers={400003: h},
                         bodies={"400003_QueenOfHatred": {"S1", "Guard"}}) as g:
            res = build.build(["qoh-id"], "game", "cache", data, log=lambda *a: None)
            with open(os.path.join(data, "built", "helpers", "manifest.json")) as f:
                man = json.load(f)
        self.assertTrue(res["qoh-id"][0], res)
        self.assertEqual(g.written["clones"], {10398: 10312})
        self.assertEqual(set(g.written["swaps"]), {10398})                  # the base identity is untouched
        swap = g.written["swaps"][10398]
        self.assertEqual((swap["appearance"], swap["attributeList"], swap["defenseSkillIDList"]),
                         ("400003_QueenOfHatred", [{"skillId": 1, "number": 3}], [2]))
        self.assertEqual(man["identities"], [{"id": 10398, "base": 10312, "folder": 10312, "name": "Qoh",
                                              "color": "#ffe096", "unlock": "black-forest"}])
        from limbus_skins import client                     # its colour reaches the game's text, not the manifest's words
        self.assertEqual(client.coloured("Qoh", man["identities"][0]), "<color=#ffe096>Qoh</color>")
        self.assertEqual(client.coloured("Qoh", {"color": "red><b"}), "Qoh")
        self.assertEqual(man["skins"], ["qoh-id"])
        self.assertEqual(base, {"id": 10312, "appearance": "10312_X", "attributeList": [{"skillId": 9}]})


class Covers(unittest.TestCase):
    """An ally's own card pictures, cut from its villain's story portrait (covers.py)."""

    def test_the_body_is_the_portraits_largest_sprite(self):
        from PIL import Image
        from limbus_skins import covers
        tex = Image.new("RGBA", (100, 100), (0, 0, 0, 0))
        tex.paste((200, 0, 0, 255), (10, 10, 60, 90))       # the body: x 10-60, y 10-90 (top-down)
        tex.paste((0, 0, 200, 255), (70, 10, 90, 30))       # a face tile
        body = covers.body(tex, [(70, 70, 20, 20), (10, 10, 50, 80)])   # Unity rects, bottom-up
        self.assertEqual(body.size, (50, 80))
        self.assertEqual(body.getpixel((25, 40)), (200, 0, 0, 255))
        with self.assertRaises(ValueError):
            covers.body(tex, [])

    def test_every_card_picture_at_the_games_own_sizes(self):
        from PIL import Image
        from limbus_skins import covers
        art = Image.new("RGBA", (300, 900), (0, 0, 0, 0))
        art.paste((240, 240, 240, 255), (100, 50, 200, 880))
        stock = {"": Image.new("RGB", (192, 108), (40, 40, 40)), "_info": Image.new("RGB", (54, 83)),
                 "_profile": Image.new("RGB", (26, 26)), "_profile_support_personality": Image.new("RGB", (20, 98))}
        pics = covers.pictures(art, stock)
        self.assertEqual({s: im.size for s, im in pics.items()}, {s: im.size for s, im in stock.items()})
        self.assertTrue(all(im.mode == "RGB" for im in pics.values()))    # opaque: DXT1 would punch holes
        # an identity without some picture of its own (no profile portrait): the game's usual size
        pics = covers.pictures(art, {"": stock[""]})
        self.assertEqual({s: im.size for s, im in pics.items()},
                         {"": (192, 108), "_info": (537, 827), "_profile": (256, 256), "_profile_support_personality": (197, 982)})
        # an identity whose card isn't in the cache at all: the usual sizes, over the art itself
        self.assertEqual({s: im.size for s, im in covers.pictures(art, {}).items()}, covers.SIZES)
        # a spear held above the head: the face is set by hand, and the pfp centres on it
        tall = Image.new("RGBA", (300, 900), (0, 0, 0, 0))
        tall.paste((240, 240, 240, 255), (20, 0, 40, 880))         # the spear, from the top
        tall.paste((0, 0, 255, 255), (130, 300, 230, 880))          # the body
        tall.paste((255, 0, 0, 255), (160, 220, 200, 300))          # the face
        pfp = covers.pictures(tall, {"": stock[""]}, face=(180, 260))["_profile"]
        r, g, b = pfp.getpixel((128, 118))
        self.assertTrue(r > 200 and g < 60 and b < 60, (r, g, b))
        self.assertEqual(covers.file_name(10999, "_info"), "10999_normal_info.dxt")
        self.assertEqual(covers.file_name(10999, ""), "10999_normal.dxt")

    def test_a_cutout_with_a_background_of_its_own_stands_on_it(self):
        from PIL import Image
        from limbus_skins import covers
        art = Image.new("RGBA", (300, 900), (0, 0, 0, 0))
        art.paste((240, 240, 240, 255), (100, 50, 200, 880))
        stock = {"": Image.new("RGB", (192, 108), (0, 0, 200))}       # the borrowed identity's card: blue
        bg = Image.new("RGBA", (64, 36), (200, 0, 0, 255))             # the character's own floor: red
        for suffix, im in covers.pictures(art, stock, bg=bg).items():
            r, g, b = im.getpixel((1, 1))                              # a corner, behind the figure
            self.assertTrue(r > 100 and b < 60, (suffix, (r, g, b)))
        r, g, b = covers.pictures(art, stock)[""].getpixel((1, 1))   # none of its own: the card's, dimmed
        self.assertTrue(b > r, (r, g, b))

    def test_the_pfp_frames_on_a_point_of_its_own(self):
        # a card frames on the top of the head (chibi heads are big); a pfp on the face itself
        from PIL import Image
        from limbus_skins import covers
        art = Image.new("RGBA", (300, 900), (0, 0, 0, 0))
        art.paste((240, 240, 240, 255), (60, 40, 240, 880))         # the body
        art.paste((255, 0, 0, 255), (110, 140, 190, 200))           # the eyes, well below the head's top
        pics = covers.pictures(art, {"": Image.new("RGB", (192, 108))}, face=(150, 45), pfp_face=(150, 170))
        r, g, b = pics["_profile"].getpixel((128, 128))
        self.assertTrue(r > 200 and g < 60, (r, g, b))
        r, g, b = covers.pictures(art, {"": Image.new("RGB", (192, 108))}, face=(150, 45))["_profile"].getpixel((128, 128))
        self.assertFalse(r > 200 and g < 60, "without a point of its own the pfp frames on the card's")

    def test_a_mods_own_card_and_only_what_it_drew(self):
        # friend, 11-25: "set the id cards for verity and the rest of the mods ... the ones come shipped
        # with the mods" - but a mod whose bundle carries the game's card unchanged adds nothing
        from PIL import Image
        from limbus_skins import covers
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(covers.mod_cards(d), {})                          # no bundles: no card
        stock = {"": Image.new("RGB", (192, 108), (10, 20, 30)), "_profile": Image.new("RGB", (26, 26), (40, 40, 40))}
        mod = {"_of": 11113, "": Image.new("RGB", (192, 108), (10, 20, 30)),      # the stock card, as it was
               "_profile": Image.new("RGB", (26, 26), (200, 0, 0)),             # a pfp drawn anew
               "_info": Image.new("RGB", (54, 83), (0, 200, 0))}                # none in stock to compare: kept
        self.assertEqual(sorted(covers.changed(mod, stock)), ["_info", "_profile"])
        from limbus_skins.build import catalog
        sk = catalog()
        self.assertEqual((sk["dulcinea-id"]["card_mod"], sk["hohenheim-id"]["card_mod"]),
                         ("Playable_Dulcinea__Unity_6000", "hohenheim"))

    def test_any_identity_can_have_a_pfp_picture(self):
        # friend, 11-25: pictures for Vergilius, Roland, Bari and Netzach - the player's own (art/pfps),
        # never shipped; a skin whose picture isn't on this machine keeps the rest of its card
        from PIL import Image
        from limbus_skins import covers
        with tempfile.TemporaryDirectory() as data:
            os.makedirs(os.path.join(data, "art", "pfps"))
            pic = Image.new("RGBA", (300, 500), (0, 0, 255, 255))
            pic.paste((255, 0, 0, 255), (50, 40, 250, 240))
            pic.save(os.path.join(data, "art", "pfps", "vergilius.png"))
            got = covers.pfp_picture(data, "vergilius", [50, 40, 200])
            self.assertEqual((got.size, got.getpixel((5, 5))), ((200, 200), (255, 0, 0, 255)))
            self.assertEqual(covers.pfp_picture(data, "vergilius").size, (300, 300))     # no box: its middle
            for bad in ("nobody", "../vergilius", "", None):
                with self.assertRaises(covers.CoverError):
                    covers.pfp_picture(data, bad)
            with self.assertRaises(covers.CoverError):
                covers.pfp_picture(data, "vergilius", [200, 0, 200])                     # past its edge
        from limbus_skins.build import catalog
        sk = catalog()
        self.assertEqual({k for k in sk if sk[k].get("pfp") == "bari"}, {"bari-id", "bari-ishmael", "bari-salsu", "faust-bari"})

    def test_a_pfp_picture_of_its_own(self):
        # friend, 11-25: Black Silence Redux's pfp is their own picture - "mostly the head and his face
        # but the sword should also be a lil there" (card.json profile_box), the cards stay the art's
        from PIL import Image
        from limbus_skins import cards, covers
        with tempfile.TemporaryDirectory() as d:
            Image.new("RGBA", (300, 900), (240, 240, 240, 255)).save(os.path.join(d, "normal.png"))
            pic = Image.new("RGBA", (400, 200), (0, 0, 255, 255))
            pic.paste((255, 0, 0, 255), (100, 20, 220, 140))            # the head, in the box
            pic.save(os.path.join(d, "profile.png"))
            with open(os.path.join(d, "card.json"), "w") as f:
                json.dump({"profile_box": [100, 20, 120]}, f)
            art = cards.load_art(d)
            self.assertEqual(art["profile"].size, (120, 120))
            pics = covers.pictures(art["normal"], {"": Image.new("RGB", (192, 108))}, pfp_art=art["profile"])
            self.assertEqual(pics["_profile"].size, covers.SIZES["_profile"])
            self.assertEqual(pics["_profile"].getpixel((5, 5)), (255, 0, 0))    # all head, no blue around it
            self.assertNotEqual(pics[""].getpixel((96, 54))[2], 255)            # the card isn't the pfp picture
            with open(os.path.join(d, "card.json"), "w") as f:
                json.dump({"profile_box": [300, 0, 300]}, f)                  # past its edge
            with self.assertRaises(cards.CardError):
                cards.load_art(d)
            os.remove(os.path.join(d, "card.json"))
            self.assertEqual(cards.load_art(d)["profile"].size, (200, 200))      # no box: its middle

    def test_a_title_background_fills_the_screen_and_a_logo_keeps_its_alpha(self):
        import struct
        import texture2ddecoder
        from PIL import Image
        from limbus_skins import title
        with tempfile.TemporaryDirectory() as d:
            tall = os.path.join(d, "tall.png")
            Image.new("RGB", (1000, 2000), (200, 0, 0)).save(tall)
            with open(title.save(tall, d), "rb") as f:
                raw = f.read()
            self.assertEqual(struct.unpack("<4sHHHH", raw[:12]), (b"LSD1", 1920, 1080, 1920, 1080))
            px = texture2ddecoder.decode_bc1(raw[16:], 1920, 1080)      # BGRA
            mid = 540 * 1920 * 4
            self.assertEqual(px[mid + 2], 0)                            # a portrait: black at the side
            self.assertGreater(px[mid + 960 * 4 + 2], 150)              # and itself in the middle
            self.assertEqual(title.frame(Image.new("RGB", (1600, 1000)), title.SCREEN).size, title.SCREEN)
            with open(title.save(tall, d, stretch=True), "rb") as f:
                px = texture2ddecoder.decode_bc1(f.read()[16:], 1920, 1080)
            self.assertGreater(px[mid + 2], 150)                        # stretched: the picture reaches the side
            logo = Image.new("RGBA", (400, 100), (0, 0, 0, 0))
            logo.paste((255, 255, 255, 255), (0, 0, 200, 100))          # left half solid, right clear
            src = os.path.join(d, "logo.png")
            logo.save(src)
            with open(title.save(src, d, logo=True), "rb") as f:
                raw = f.read()
            magic, w, h, sw, sh = struct.unpack("<4sHHHH", raw[:12])
            self.assertEqual((magic, sw, sh), (b"LSD5", 800, 200))    # fit to the logo's box, x2 at most
            self.assertEqual(len(raw), 16 + (w // 4) * (h // 4) * 16)
            px = texture2ddecoder.decode_bc3(raw[16:], w, h)            # BGRA, rows bottom-up
            row = (h - 1 - 100) * w * 4                                 # a row in the middle
            self.assertEqual(px[row + 3], 255)                         # left: solid
            self.assertEqual(px[row + 700 * 4 + 3], 0)                 # right: see-through
            self.assertEqual(sorted(title.files(d)), ["background.dxt", "logo.dxt"])
            title.clear(d, logo=True)
            self.assertEqual(sorted(title.files(d)), ["background.dxt"])
            title.clear(d)                                              # the game's own, not the default
            self.assertEqual(sorted(title.files(d)), ["off"])
            title.save(tall, d)
            self.assertEqual(sorted(title.files(d)), ["background.dxt"])

    def test_a_cover_is_saved_as_the_games_own_dxt1(self):
        # this Limbus build has no image decoder (ImageConversion.LoadImage is stripped): the
        # client patch hands Texture2D.LoadRawTextureData DXT1 blocks, rows bottom-up as Unity's
        import struct
        from PIL import Image
        from limbus_skins import covers
        img = Image.new("RGB", (537, 827), (0, 0, 255))
        img.paste((255, 0, 0), (0, 0, 537, 10))                     # red along the top
        raw = covers.dxt1_file(img)
        magic, w, h, sw, sh = struct.unpack("<4sHHHH", raw[:12])
        self.assertEqual((magic, w, h, sw, sh), (b"LSD1", 540, 828, 537, 827))   # padded to 4
        self.assertEqual(len(raw), 16 + (540 // 4) * (828 // 4) * 8)
        import texture2ddecoder
        px = texture2ddecoder.decode_bc1(raw[16:], 540, 828)         # BGRA
        row = lambda y: px[(y * 540) * 4:(y * 540) * 4 + 4]          # noqa: E731 - bottom-up rows
        self.assertTrue(row(826)[2] > 200 and row(826)[0] < 60, row(826))   # the picture's top: red
        self.assertTrue(row(0)[0] > 200 and row(0)[2] < 60, row(0))         # its bottom: blue (BGRA)
        self.assertTrue(max(row(827)[:3]) < 30, row(827))                  # above it: padding


class CoverBuild(unittest.TestCase):
    def build(self, idles):
        from PIL import Image
        from limbus_skins import build, covers
        skins = {"a": {"key": "a", "kind": "repaint", "identity": 10101, "source": "A_App", "ally": 10198, "cover": "A_EGO"},
                 "b": {"key": "b", "kind": "repaint", "identity": 10102, "source": "A_App", "ally": 10197, "cover": "Unseen"}}
        unit = {"id": 9, "appearance": "A_App", "attributeList": [{"skillId": 1}], "defenseSkillIDList": [2]}
        art = Image.new("RGBA", (100, 300), (0, 0, 0, 0))
        art.paste((250, 250, 250, 255), (30, 20, 70, 290))
        stock = {"": Image.new("RGB", (96, 54)), "_info": Image.new("RGB", (27, 41)), "_profile": Image.new("RGB", (16, 16)),
                 "_profile_support_personality": Image.new("RGB", (10, 49))}
        out = {}
        with tempfile.TemporaryDirectory() as data, \
                FakeGame(skins, {10101: {"id": 10101}, 10102: {"id": 10102}}, {"A_App": [unit]}, bodies={"A_App": {"S1", "Guard"}}), \
                mock.patch.object(covers, "portraits", return_value={"A_EGO": art}), \
                mock.patch.object(covers, "idle_frames", return_value=idles) as idle, \
                mock.patch.object(covers, "stock_pictures", return_value=stock) as sp:
            res = build.build(["a-id", "b-id"], "game", "cache", data, log=lambda *a: None)
            for k in ("a-id", "b-id"):
                d = os.path.join(data, "built", k + build.COVER)
                if os.path.exists(d):
                    with open(os.path.join(d, "manifest.json")) as f:
                        out[k] = (json.load(f), sorted(os.listdir(os.path.join(d, "pics"))))
        return res, out, idle, sp

    def test_an_ally_with_a_cover_gets_its_own_card_pictures(self):
        res, out, idle, sp = self.build({})
        man, pics = out["a-id"]
        self.assertEqual((man["identity"], man["from"]), (10198, "story A_EGO"))
        self.assertEqual(pics, ["10198_normal.dxt", "10198_normal_info.dxt", "10198_normal_profile.dxt",
                                "10198_normal_profile_support_personality.dxt"])
        sp.assert_any_call("game", "cache", 10101)                  # sized by its folder's own card
        self.assertEqual(idle.call_args[0][3], {"A_App"})          # the body each ally wears
        self.assertTrue(res["a-id"][0] and "cover: story A_EGO" in res["a-id"][1], res)
        self.assertNotIn("b-id", out)                               # no portrait, no idle: its folder's card
        self.assertTrue(res["b-id"][0] and "no cover" in res["b-id"][1], res)

    def test_its_pfp_is_its_body_standing_idle_and_no_portrait_means_idle_everywhere(self):
        from PIL import Image
        stand = Image.new("RGBA", (120, 360), (0, 0, 0, 0))
        stand.paste((255, 0, 0, 255), (40, 10, 80, 60))             # a red head
        stand.paste((0, 0, 255, 255), (30, 60, 90, 350))            # a blue body
        res, out, _, _ = self.build({"A_App": stand})
        self.assertEqual(out["a-id"][0]["from"], "story A_EGO + idle A_App")
        self.assertEqual(out["b-id"][0]["from"], "idle A_App")      # its portrait isn't cached: the idle frame for all
        self.assertEqual(len(out["b-id"][1]), 4)
        self.assertTrue(res["b-id"][0] and "cover: idle A_App" in res["b-id"][1], res)

    def test_a_name_survives_a_build_of_other_skins_and_carries_its_folders_text(self):
        from limbus_skins import build, game
        skins = {"a": {"key": "a", "kind": "kit", "identity": 10101, "name": "Ace", "game_title": "The\nAce",
                       "moves": {"1": {"coins": [1, 1]}}},
                 "b": {"key": "b", "kind": "kit", "identity": 10101, "name": "Bee", "moves": {"1": {"coins": [1, 1]}}}}
        text = {10101: {"id": 10101, "title": "LCB\nSinner", "name": "Yi Sang"}}
        with tempfile.TemporaryDirectory() as data:
            os.makedirs(os.path.join(data, "built"))
            with open(os.path.join(data, "built", "names.json"), "w") as f:
                json.dump({"names": [{"skin": "kept", "identity": 10204, "name": "Kromer"},
                                     {"skin": "a", "identity": 10101, "name": "old"}]}, f)
            with FakeGame(skins, {10101: {"id": 10101, "attributeList": [{"skillId": 1}], "defenseSkillIDList": [2]}}), \
                    mock.patch.object(game, "names", return_value=text):
                build.build(["a"], "game", "cache", data, log=lambda *a: None)
            with open(os.path.join(data, "built", "names.json")) as f:
                named = {e["skin"]: e for e in json.load(f)["names"]}
        self.assertEqual(named["kept"]["name"], "Kromer")                 # not in this build: kept
        self.assertEqual((named["a"]["name"], named["a"]["title"], named["a"]["folder_title"], named["a"]["folder_name"]),
                         ("Ace", "The\nAce", "LCB\nSinner", "Yi Sang"))

    def test_a_cover_arts_own_background_goes_behind_it(self):
        from PIL import Image
        from limbus_skins import build, covers
        skins = {"x-id": {"key": "x-id", "kind": "identity", "identity": 10193, "base": 10101, "cover_art": "x"}}
        with tempfile.TemporaryDirectory() as data:
            d = os.path.join(data, "art", "cards", "x")
            os.makedirs(d)
            fig = Image.new("RGBA", (100, 300), (0, 0, 0, 0))
            fig.paste((250, 250, 250, 255), (30, 20, 70, 290))
            fig.save(os.path.join(d, "normal.png"))
            Image.new("RGB", (64, 36), (200, 0, 0)).save(os.path.join(d, "bg.png"))
            with FakeGame(skins, {10101: {"id": 10101}}), \
                    mock.patch.object(covers, "idle_frames", return_value={}), \
                    mock.patch.object(covers, "stock_pictures", return_value={"": Image.new("RGB", (96, 54))}), \
                    mock.patch.object(covers, "pictures", wraps=covers.pictures) as pics:
                res = build.build(["x-id"], "game", "cache", data, log=lambda *a: None)
        self.assertTrue(res["x-id"][0] and "cover: art x" in res["x-id"][1], res)
        self.assertEqual(pics.call_args.kwargs.get("bg").getpixel((1, 1))[:3], (200, 0, 0))

    def test_an_identity_with_art_of_its_own_takes_its_pfp_from_the_art_not_the_body_it_wears(self):
        # friend, 2026-11-14: "rework the already existing ids and their cards" - binah-id's pfp was
        # LCB Rodion's face (the body it wears), under Binah's card art
        from PIL import Image
        from limbus_skins import build, covers
        skins = {"x-id": {"key": "x-id", "kind": "identity", "identity": 10193, "base": 10101, "cover_art": "x"}}
        stand = Image.new("RGBA", (120, 360), (0, 0, 0, 0))
        stand.paste((0, 0, 255, 255), (30, 10, 90, 350))           # the sinner's body: blue
        with tempfile.TemporaryDirectory() as data:
            d = os.path.join(data, "art", "cards", "x")
            os.makedirs(d)
            fig = Image.new("RGBA", (100, 300), (0, 0, 0, 0))
            fig.paste((250, 0, 0, 255), (30, 20, 70, 290))          # the character's art: red
            fig.save(os.path.join(d, "normal.png"))
            with FakeGame(skins, {10101: {"id": 10101, "appearance": "10101_X"}}), \
                    mock.patch.object(covers, "idle_frames", return_value={"10101_X": stand}), \
                    mock.patch.object(covers, "stock_pictures", return_value={"": Image.new("RGB", (96, 54))}), \
                    mock.patch.object(covers, "pictures", wraps=covers.pictures) as pics:
                res = build.build(["x-id"], "game", "cache", data, log=lambda *a: None)
        self.assertTrue(res["x-id"][0], res)
        self.assertIsNone(pics.call_args.kwargs.get("pfp"))           # the pfp comes from the art too
        self.assertNotIn("idle", res["x-id"][1].split("cover:")[1])

    def test_the_pfp_role_alone_takes_the_idle_frame(self):
        from PIL import Image
        from limbus_skins import covers
        story = Image.new("RGBA", (100, 300), (0, 0, 0, 0))
        story.paste((250, 250, 250, 255), (30, 20, 70, 290))        # white
        stand = Image.new("RGBA", (120, 360), (0, 0, 0, 0))
        stand.paste((255, 0, 0, 255), (30, 10, 90, 350))            # red
        pics = covers.pictures(story, {}, pfp=stand)
        r, g, b = pics["_profile"].getpixel((128, 128))
        self.assertTrue(r > 200 and g < 60, (r, g, b))
        r, g, b = pics["_info"].getpixel((268, 413))
        self.assertTrue(r > 200 and g > 200, (r, g, b))
        # a battle sprite: a spear held up beside it and a charm floating over its head aren't its face
        sprite = Image.new("RGBA", (400, 900), (0, 0, 0, 0))
        sprite.paste((200, 200, 200, 255), (20, 0, 32, 900))        # the spear: thin, the whole height
        sprite.paste((255, 0, 255, 255), (170, 60, 230, 110))       # the charm, with a gap under it
        sprite.paste((255, 0, 0, 255), (130, 200, 270, 420))        # the head
        sprite.paste((0, 0, 255, 255), (140, 420, 260, 890))        # the body
        x, y = covers.sprite_face(sprite)
        self.assertTrue(180 <= x <= 220 and 200 < y < 420, (x, y))
        r, g, b = covers.pictures(story, {}, pfp=sprite)["_profile"].getpixel((128, 128))
        self.assertTrue(r > 200 and g < 60 and b < 60, (r, g, b))  # the pfp is the head
        self.assertIsNone(covers.sprite_face(Image.new("RGBA", (10, 10))))
        self.assertEqual(covers.idle_body({"helper": 7}, {}, {7: {"appearance": "H_App"}}), "H_App")
        self.assertEqual(covers.idle_body({"source": "B_App", "base": 1}, {1: {"appearance": "X"}}, {}), "B_App")
        self.assertEqual(covers.idle_body({"base": 1}, {1: {"appearance": "X"}}, {}), "X")


class SkinPfps(unittest.TestCase):
    """Every other skin's pfp: its body standing idle in a fight, as the skin makes it look."""

    @staticmethod
    def stand():
        from PIL import Image
        img = Image.new("RGBA", (120, 360), (0, 0, 0, 0))
        img.paste((255, 0, 0, 255), (40, 10, 80, 60))           # a red head
        img.paste((0, 0, 255, 255), (30, 60, 90, 350))          # a blue body
        return img

    def run_pfps(self, built_idle, cached, results=None, stale=()):
        from PIL import Image
        from limbus_skins import build, covers
        skins = {"rep": {"key": "rep", "kind": "repaint", "identity": 10101},
                 "hel": {"key": "hel", "kind": "helper", "identity": 10301, "helper": 7},
                 "bos": {"key": "bos", "kind": "boss", "identity": 10501, "source": "B_App"},
                 "kit": {"key": "kit", "kind": "kit", "identity": 10115},
                 "ally-id": {"key": "ally-id", "kind": "identity", "identity": 10198, "base": 10101}}
        keys = list(skins)
        results = results or {k: (True, "built") for k in keys}
        ids = {10101: {"appearance": "10101_App"}, 10301: {"appearance": "10301_App"}, 10501: {"appearance": "10501_App"}}
        out, logged = {}, []
        with tempfile.TemporaryDirectory() as data:
            root = os.path.join(data, "built")
            for k in stale:
                os.makedirs(os.path.join(root, k + build.COVER, "pics"))
            with mock.patch.object(covers, "idle_frames", return_value=cached) as frames, \
                    mock.patch.object(covers, "built_idle", side_effect=built_idle) as own, \
                    mock.patch.object(covers, "stock_pictures", return_value={"_profile": Image.new("RGB", (16, 16))}):
                build._pfps(keys, skins, results, ids, {7: {"appearance": "H_App"}}, set(), "game", "cache", data, root,
                            logged.append)
                for k in keys:
                    d = os.path.join(root, k + build.COVER)
                    if os.path.exists(d):
                        with open(os.path.join(d, "manifest.json")) as f:
                            out[k] = (json.load(f), sorted(os.listdir(os.path.join(d, "pics"))))
            return out, results, frames, own, root, logged

    def test_a_repaint_shows_its_own_build_and_a_helper_or_boss_the_games_body(self):
        out, results, frames, own, root, _ = self.run_pfps(lambda files, app: self.stand(),
                                                           {"H_App": self.stand(), "B_App": self.stand()})
        man, pics = out["rep"]
        self.assertEqual((man["kind"], man["pfp"], man["identity"], man["skins"], man["from"]),
                         ("cover", True, 10101, ["rep"], "idle 10101_App"))
        self.assertEqual(pics, ["10101_normal_profile.dxt"])          # the pfp alone: the card stays the game's
        own.assert_called_once_with(os.path.join(root, "rep", "files"), "10101_App")   # in its own colours
        self.assertEqual(frames.call_args[0][3], {"H_App", "B_App"})  # the others as the game draws them
        self.assertEqual(out["hel"][0]["from"], "idle H_App")
        self.assertEqual(out["bos"][0]["from"], "idle B_App")
        self.assertNotIn("kit", out)                                   # moves only: it looks as it did
        self.assertNotIn("ally-id", out)                               # an ally's cover is covers.py's
        self.assertTrue(results["rep"][0] and "pfp: idle 10101_App" in results["rep"][1], results)

    def test_without_an_idle_frame_the_game_keeps_its_pfp_and_an_old_one_goes(self):
        out, results, _, _, root, logged = self.run_pfps(lambda files, app: None, {}, stale=("rep", "hel"))
        self.assertEqual(out, {})
        self.assertFalse(os.path.exists(os.path.join(root, "rep.cover")))
        self.assertTrue(results["rep"][0] and "no pfp" in results["rep"][1], results)    # the skin itself is fine
        self.assertTrue(any("pfp hel" in line for line in logged), logged)

    def test_a_skin_that_failed_to_build_gets_no_pfp(self):
        from limbus_skins import build
        res = {k: (True, "built") for k in ("rep", "hel", "bos", "kit", "ally-id")}
        res["rep"] = (False, "audit: wrong")
        out, results, _, own, _, _ = self.run_pfps(lambda files, app: self.stand(), {"H_App": self.stand()},
                                                   results=res, stale=("rep",))
        self.assertNotIn("rep", out)
        own.assert_not_called()
        self.assertEqual(results["rep"], (False, "audit: wrong"))
        self.assertIn("hel", out)
        self.assertEqual(build.FORMAT, 102)                            # 102: drawn bodies ease between their frames (ease.py), kits evened by level (level_kits), every boss has moves of its own and a guard, Zena and Baral after Ayin; 101: the Parts' stages are focused encounters (abnormality-unit copies of the fights' enemies), pfps framed by hand (pfp_frame), Saberspark and Big Bird ship; 100: fights may speak in battle (battlelines.txt: a round, an HP share or a skill), a boss may flee (flee.txt); 99: pfps for Baral, Limbus Philip and Elite Redux v2; the Purgatorio Part card ships; 98: local story backgrounds (local-skins.json "backgrounds"); 97: prayers may be cards, "<NAME> CASTED PRAYER" over the sinner's Canto (prayers.txt's 7th column); 96: stages with mid-battle scenes carry a stage script (Normal) to play them; 95: scenes may play songs of their own (scenesongs.txt), prayers may be a scene (story "pray"); 94: a fight may open with lines (openings.txt); 93: prayers spoken in the battle's dialogue, no cards; 92: a fight may end in prayers (prayer cards, prayers.txt); 91: the pfp pictures ship with limbus-skins (a stranger's build draws them too); 90: Roland of Ruina's Furioso made on Rien's 9-coin special (attack weight 9, coins at random among its targets, the first on the main one), its motion his pages' timelines in turn (slots chain); 89: Roland of Ruina and Gebura twice the Apocalypse Bird (HP and its growth, speed, power), Adam and One Sin taller by their wings and halo, Ayin's last form One Sin; 88: Roland of Ruina plays one Ruina page a skill (attack slots of his own, each die's pose held a coin, Furioso four times slower, no donor effects), an identity's pages burn on its own side, a held pose packed once; 87: straight drawings premultiplied on premultiplied pages (no pale rim), Ayin phases Abram, X, Adam, One Sin, the Apocalypse Bird half again taller, guard and evade drawn for bodies with none (Kromer, Niko, Linamovible); 86: only a character's own drawn attack effects (no glow, wash or hit of ours), Ruina cards and pfps from the Library's story standings, Ayin the Patron Librarian alone plus an identity per phase, MUGA, a tall Apocalypse Bird; 85: Roland's Furioso (every weapon lands its own blow, motion.flurry), Ayin on his own workshop body (shipped) with his realized form; 84: bosses change form in place (phases), the Library's memories mid-battle; 83: drawn characters play every frame they're drawn in (frames.py), LobCorp's Spine 3.x rigs posed for real (spine.as_v4: the Apocalypse Bird, the Long Bird, WhiteNight re-cut); 82: bodies with a voice of their own say none of their donor's lines, Roland v2 on Roland's pages; 81: Purgatorio stages may play songs of their own (Canto IV: Argalia's, Gone Angels, the distorted Ensemble), named on a card as the fight opens; 80: story standings laid out as the game's pages (whole figure 70% of 2048, feet on the foot), Argalia's whole Ruina story sprites, the Black Forest's birds as Twilight's story illustrations; 79: black coins at grade 9 (break everything, never broken), Purgatorio stages carry their mid-battle scenes in story "others"; 78: Canto IV staged like the game's stories (sprites talk, Ruina CGs fade in through GetCG); 77: Roland and Argalia voiced in the story only (friend); 76: voices in the fight (enter/half/one moments); 75: voiced stories (poem, Argalia), story assets shipped; 74: Greencliff a still, very thin green drawing (tint.still_body, islands_off); 73: hair-thin; 72: balanced then buffed (buffs.json), Canto IV in three stages, Greencliff keeps his head, Ayin sinner-sized; 71: Ayin measured to his drawn top (full size), Roland v1 99/30 without Ruina dice; 70: story characters smaller and facing each other; 69: Roland overwhelming, gold coins until StrikeCoin's black; 68: review fixes (boss-form guards kept, broken pass on new ids only, black coins on own skills); 67: every Black Silence motion of Ruina's, his own story standing; 66: black coins are Muga's purple coins tinted black; 65: Ayin's stage on Keter's floor (story backgrounds of our own); 64: the Black Silence boss's coins black too; 63: Roland v2 back to its own moves with his icons, v1 friend's pfp; 62: the Ayin kit no longer shares the Ayin fight's key; 61: Roland v2 gets v1's kit and icons, v1 its own pfp; 60: the Black Silence's black coins and -45 SP; 59: songs on Purgatorio's stages, Ayin's own; 58: standings carry their words for the client; 57: Ayin stands on the ground (workshop pivots); 56: story characters of our own (standings); 55: fights play story scenes mid-battle; 54: no story pictures at all (Twilight keeps its fusion); 53: Ayin in five phases, bosses of their own (no T Corp. passives, guard or badge); 52: no pop-up story pictures on Blue Reverberation and Ayin (their stories are Purgatorio's); 51: Purgatorio in Cantos; 50: Purgatorio (a map part of its own, stages with stories); 49: Ayin panels use his story standings; 48: Roland the assistant named in Blue Reverberation; 47: Blue Reverberation and Ayin carry written stories; 46: the yellow girl on In the Name of Love and Hate (10312), none on 10913; 45: pfp crops swapped (Vespa/Ezra, the magical girls); 44: pfp pictures also cut the identity select card, the game's own identities get them (built/pfps); 43: donor effects stripped whole (meshes, marks, numbered effect frames), pfp pictures, skills past three (hidden, chained, dealt), mod icons per skill; 42: enemy patterns on their own skills, fight bodies of their own, a skin spared the broken pass; 41: mod bodies fitted to another kit, mid-fight forms, skill icons, kept texts; 40: own identities made broken; 39: fight enemies' own sounds; 38: Twilight back to its working setup; 37: Nothing There speaks, no entrance cards for it or WhiteNight; 36: boss entrances, boss hits, cards in colour, map changes; 35: shorter burning pages, bosses at their bodies' size; 34: Ruina bodies move like Limbus (motion.py); 33: a fight carries its enemies' burning pages; 32: identities with skills of their own; 31: a fight carries its story and its enemies of its own; 28: the shared build records bodies with no death of their own
        # 29: identities of our own moved off ids two of them shared (10593, 10894, 10796), and the
        # builds word each named identity for the client patch (title, and the folder's own text)
        # 30: an identity with art of its own takes its pfp from that art, not the sinner's body it wears

    def test_the_pfp_is_framed_on_the_sprites_head_at_the_identitys_size(self):
        from PIL import Image
        from limbus_skins import covers
        pic = covers.profile(self.stand(), {})
        self.assertEqual(pic.size, (256, 256))
        red = [(x, y) for y in range(0, 256, 4) for x in range(0, 256, 4)
               if (lambda p: p[0] > 200 and p[1] < 60 and p[2] < 60)(pic.getpixel((x, y)))]
        self.assertTrue(red, "the head is in the pfp")
        self.assertLess(sum(y for _, y in red) / len(red), 128)            # in its upper half, the body below
        self.assertEqual(covers.profile(self.stand(), {"_profile": Image.new("RGB", (40, 40))}).size, (40, 40))


class Audit(unittest.TestCase):
    SKILLS = {1: {"id": 1, "skillData": [{"skillMotion": "S1"}]}, 2: {"id": 2, "skillData": [{"skillMotion": "S7"}]},
              9: {"id": 9, "skillData": [{"skillMotion": "Guard", "defType": "GUARD"}]}}

    def test_a_sound_record_has_no_findings(self):
        from limbus_skins import audit
        rec = {"id": 10999, "attributeList": [{"skillId": 1, "number": 3}], "defenseSkillIDList": [9]}
        passives = {"battlePassiveList": [{"level": 1, "passiveIDList": [50]}]}
        self.assertEqual(audit.record(rec, self.SKILLS, {"S1", "Guard"}, {50}, passives), [])

    def test_what_would_freeze_or_break_a_fight_is_found(self):
        from limbus_skins import audit
        rec = {"id": 10999, "attributeList": "[{'skillId': 2, 'number': 1}, {'skillId': 7}]", "defenseSkillIDList": [9]}
        found = audit.record(rec, self.SKILLS, {"S1", "Guard"}, {50},
                             {"supporterPassiveList": [{"passiveIDList": [51]}]})
        self.assertEqual(found, ["passive 51 isn't in the game's data", "skill 2's motion S7 isn't one its body has",
                                 "skill 7 isn't in the game's data"])
        self.assertEqual(audit.record({"attributeList": [{"skillId": 1, "number": 0}], "defenseSkillIDList": []},
                                      self.SKILLS), ["no defense skill", "nothing in the deck"])


class Cards(unittest.TestCase):
    """ID card pictures drawn from card art (limbus_skins/cards.py)."""

    @staticmethod
    def figure(w=200, h=600, head=(100, 60, 40)):
        """A cut-out: a red head (circle) on a grey body, on transparency."""
        from PIL import Image, ImageDraw
        im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        d.rectangle([60, 100, 140, h - 10], fill=(90, 90, 90, 255))
        x, y, r = head
        d.ellipse([x - r, y - r, x + r, y + r], fill=(255, 0, 0, 255))
        return im

    def test_a_cut_out_is_told_from_a_whole_picture(self):
        from PIL import Image
        from limbus_skins import cards
        self.assertTrue(cards.is_cutout(self.figure()))
        self.assertFalse(cards.is_cutout(Image.new("RGBA", (50, 50), (10, 20, 30, 255))))

    def test_every_picture_keeps_its_size_and_frames_the_face(self):
        from PIL import Image
        from limbus_skins import cards
        art, stock = self.figure(), Image.new("RGB", (64, 64), (0, 0, 200))
        for role, size in (("wide", (192, 108)), ("info", (54, 83)), ("profile", (64, 64)), ("support", (20, 98))):
            img = cards.render(role, size, art, stock, face=(100, 60))
            self.assertEqual(img.size, size, role)
            self.assertEqual(img.getpixel((0, 0))[3], 255, role)            # a backdrop under the cut-out
        prof = cards.render("profile", (64, 64), art, stock, face=(100, 60))
        r, g, b, _ = prof.getpixel((32, 27))                                # the face, near the middle
        self.assertTrue(r > 200 and g < 60 and b < 60, prof.getpixel((32, 27)))

    def test_a_whole_picture_is_cut_inside_itself_around_the_face(self):
        from PIL import Image
        from limbus_skins import cards
        art = Image.new("RGBA", (400, 400), (0, 255, 0, 255))
        x, y, w, h = cards._inside((-500, -500, 1600, 900), art, (300, 100))
        self.assertTrue(0 <= x and 0 <= y and x + w <= 400.01 and y + h <= 400.01)
        self.assertAlmostEqual(w / h, 1600 / 900, places=3)                  # the shape stays the picture's

    def test_whose_card_a_skin_draws(self):
        from limbus_skins.build import card_identity, catalog
        sk = catalog()
        self.assertEqual(card_identity(sk["dulcinea-id"]), 10911)            # its folder
        self.assertEqual(card_identity(sk["vergilius-id"]), 10710)           # its base
        self.assertEqual(card_identity(sk["matthias"]), 11109)               # its own identity
        # malkuth and hokma: their identities' cards are in files of their own (p10309, p11110); the
        # other Ruina bodies' cards share unitsprite_s1_0 with roach-emperor's, so only their -ids
        # show their art (cover_art, through the client patch)
        self.assertEqual({k for k, s in sk.items() if s.get("card")},
                         {"kali", "matthias", "roach-emperor", "distorted-hohenheim", "vergilius-wildhunt", "vergilius-id",
                          "malkuth", "hokma"})
        # an ally has a cover of its own instead: the identity whose card it borrows keeps its own
        self.assertEqual((sk["dulcinea-id"]["cover"], sk["ahab-id"]["cover"]), ("Dolcinea", "Ahab_EGO"))

    def test_two_skins_drawing_the_same_card_swap_it_in_once(self):
        from limbus_skins.build import built_dirs
        with tempfile.TemporaryDirectory() as data:
            for key in ("vergilius-wildhunt", "vergilius-id"):
                d = os.path.join(data, "built", key + ".card")
                os.makedirs(os.path.join(d, "files", "ab", "cd"))
                with open(os.path.join(d, "manifest.json"), "w") as f:
                    json.dump({"skins": [key], "files": ["ab/cd"]}, f)
            got = [label for label, _ in built_dirs(data, ["vergilius-wildhunt", "vergilius-id"])]
            self.assertEqual(got, ["vergilius-wildhunt.card"])


class LibraryOfRuina(unittest.TestCase):
    def test_afterimage_trails_behind_and_keeps_the_pivot_on_the_body(self):
        from PIL import Image
        from limbus_skins import lor
        img = Image.new("RGBA", (10, 4), (255, 0, 0, 255))
        out, (px, py) = lor.afterimage(img, (0.5, 0.25), 4, copies=2)
        self.assertEqual(out.size, (18, 4))
        self.assertEqual(out.getpixel((2, 1))[3], 255)             # the body stays at the left (its front)
        self.assertTrue(0 < out.getpixel((15, 1))[3] < 255)        # ghosts fade off to the right (behind)
        self.assertAlmostEqual(px * out.width, 5.0)                # same body pixel as before
        self.assertEqual(py, 0.25)

    def test_two_forms_each_stand_the_identitys_height(self):
        from PIL import Image
        from limbus_skins import lor
        fake = {"a.pres": {"Default": (Image.new("RGBA", (10, 250)), (0.5, 0.2)), "Slash": (Image.new("RGBA", (30, 100)), (0.5, 0.0))},
                "b.pres": {"Default": (Image.new("RGBA", (10, 400)), (0.5, 0.0)), "S3": (Image.new("RGBA", (40, 400)), (0.5, 0.0))}}
        with mock.patch.object(lor, "bundle_path", lambda n: n), mock.patch.object(lor, "poses", lambda b, p, head=None: fake[b]):
            t = lor.source_table({"bundle": "a.pres", "prefab": "A", "sources": {"ego": {"bundle": "b.pres", "prefab": "B"}},
                                  "map": {"idle": ["Default"], "S1": ["Slash"], "S3": ["ego:S3"]}}, height=5.0)
        ppu = lambda k: t[k][0].read().m_PixelsToUnits  # noqa: E731
        # 200 px above the feet (a blade below them doesn't count) / 5 u, and 400 px / 5 u
        self.assertEqual((ppu("idle"), ppu("S1"), ppu("S3")), (40.0, 40.0, 80.0))
        with self.assertRaises(lor.LorError):
            with mock.patch.object(lor, "bundle_path", lambda n: n), mock.patch.object(lor, "poses", lambda b, p, head=None: fake[b]):
                lor.source_table({"bundle": "a.pres", "prefab": "A", "map": {"S3": ["nope:S3"]}})

    def test_frames_look_like_sprites_to_repaint(self):
        from PIL import Image
        from limbus_skins import lor
        a, b = lor.Frame("S1", Image.new("RGBA", (4, 4)), (0.5, 0.0), 100), lor.Frame("S2", Image.new("RGBA", (4, 4)), (0.5, 0.0), 100)
        self.assertNotEqual(a.path_id, b.path_id)
        img, s, (px, py) = repaint.render(a, mirror=True)
        self.assertEqual((s.m_PixelsToUnits, px, py), (100, 0.5, 0.0))


class OwnBodies(unittest.TestCase):
    def test_names_and_paths_are_what_the_client_patch_asks_for(self):
        from limbus_skins import ownbody
        self.assertEqual(ownbody.appearance_name(10993, "Binah"), "10993_BinahAppearance")
        self.assertEqual(ownbody.appearance_name(10410, "the red mist"), "10410_TheRedMistAppearance")
        self.assertEqual(ownbody.asset_path("10993_BinahAppearance"), "assets/myosotis/10993_binahappearance.prefab")
        self.assertRegex(ownbody.cab_name("10993_BinahAppearance"), r"^CAB-[0-9a-f]{32}$")
        self.assertNotEqual(ownbody.cab_name("a"), ownbody.cab_name("b"))
        with self.assertRaises(ownbody.OwnBodyError):
            ownbody.appearance_name(1, "!!!")

    def test_the_session_lists_only_live_bodies_with_plain_names(self):
        from limbus_skins import client
        with tempfile.TemporaryDirectory() as d:
            for key, bodies in (("a-id", [{"appearance": "1_AAppearance", "file": "1_AAppearance.bundle", "fallback": "10101_YiSang_BaseAppearance"}]),
                                ("b-id", [{"appearance": "2_BAppearance", "file": "2_BAppearance.bundle"}]),
                                ("c-id", [{"appearance": "../x", "file": "../x.bundle"}, {"appearance": "3_C", "file": "other.bundle"}])):
                out = os.path.join(d, "built", key + ".body")
                os.makedirs(out)
                for b in bodies:
                    if "/" not in b["file"]:
                        open(os.path.join(out, b["file"]), "wb").close()
                with open(os.path.join(out, "manifest.json"), "w") as f:
                    json.dump({"kind": "body", "skins": [key], "bodies": bodies}, f)
            got = client.own_bodies(d, {"a-id", "c-id"})
            self.assertEqual([(a, f, fb) for a, f, _, fb in got], [("1_AAppearance", "1_AAppearance.bundle", "10101_YiSang_BaseAppearance")])
            self.assertEqual(client.bodies_file(got), "1_AAppearance\tbodies\\1_AAppearance.bundle\t10101_YiSang_BaseAppearance\n")

    def test_a_ruina_character_stands_as_tall_as_its_entry_says(self):
        from limbus_skins import lor
        self.assertEqual(lor.stands({}, 4.0), 4.0)
        self.assertEqual(lor.stands({"scale": 0.5}, 4.0), 2.0)
        self.assertEqual(lor.stands({"stands": 1.1}, 6.49), 1.1)

    def test_a_records_own_fields_do_not_stop_its_other_edits(self):
        from limbus_skins import helpers
        x = {"id": 5, "a": 1}
        helpers.set_fields(x, {"appearance": "5_XAppearance"})
        self.assertEqual(x["appearance"], "5_XAppearance")


class OwnBodyAndItsSkin(unittest.TestCase):
    def test_an_identity_with_a_body_and_skills_of_its_own_stands_for_its_character(self):
        from limbus_skins import cli
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": d, "XDG_DATA_HOME": d, "APPDATA": d, "LOCALAPPDATA": d,
                                                                                "LIMBUS_SKINS_PATCHLC": ""}), \
                contextlib.redirect_stdout(io.StringIO()):
            cli.main(["on", "binah", "binah-id", "kali", "kali-id"])
            on = cli._state()[0]["on"]
        self.assertEqual(sorted(on), ["binah-id", "kali-id"])           # the sinners keep their own identities

    def test_such_an_identity_carries_its_characters_kit_itself(self):
        from limbus_skins import build
        sk = build.catalog()
        for key in ("binah-id", "kali-id", "chesed-id"):
            self.assertTrue(sk[key]["own_body"] and sk[key]["own_skills"])
        for key in ("binah-id", "kali-id"):                                   # no kit of its own: its character's
            self.assertEqual(sk[key]["moves"], sk[build.character(sk, key)]["moves"])
        own = sk["chesed-id"]["moves"]                                         # a kit of its own wins: its floor's pages
        self.assertTrue(all("lor_dice" in m for m in own.values()) and own != sk[build.character(sk, "chesed-id")]["moves"])
        self.assertTrue(all(m.get("onHit") or m.get("onUse") for m in own.values()))   # every skill does something
        for key in ("binah-id", "kali-id", "chesed-id"):
            self.assertEqual(sk[key]["identity"] // 100, sk[key]["base"] // 100)       # a new id in its sinner's range
        for key in ("binah-id", "kali-id", "chesed-id"):
            self.assertNotEqual(sk[key]["identity"], sk[build.character(sk, key)]["identity"])

    def test_its_skills_are_new_ids_copies_of_its_bases(self):
        from limbus_skins import helpers
        base = {"id": 10901, "attributeList": "[{'skillId': 1090101, 'number': 3}, {'skillId': 1090102, 'number': 2}, {'skillId': 1000001, 'number': 1}]",
                "defenseSkillIDList": [1090104]}
        ids = helpers.own_skill_ids(base, 10993, {1090101, 1090102, 1090104, 1000001})
        self.assertEqual(ids, {1090101: 1099301, 1090102: 1099302, 1000001: 1099391, 1090104: 1099304})
        with self.assertRaises(ValueError):
            helpers.own_skill_ids(base, 10993, {1099302})
        self.assertEqual(helpers.with_own_skills(base, ids),
                         {"attributeList": [{"skillId": 1099301, "number": 3}, {"skillId": 1099302, "number": 2}, {"skillId": 1099391, "number": 1}],
                          "defenseSkillIDList": [1099304]})
        rec = {"id": 1090101, "skillData": [{"gaksungLevel": 1, "coinList": [{}]}, {"gaksungLevel": 3}]}
        copy_ = helpers.own_skill(rec, 1099301)
        self.assertEqual((copy_["id"], copy_["textID"], copy_["skillData"][0]["iconID"]), (1099301, 1090101, 1090101))
        self.assertNotIn("textID", helpers.own_skill(rec, 1099301, own_text=True))
        self.assertNotIn("iconID", rec["skillData"][0])                               # the base's record is untouched
        self.assertEqual(helpers.own_skill(dict(rec, textID=5, skillData=[{"iconID": "x_4"}]), 7)["skillData"][0]["iconID"], "x_4")
        skin = helpers.clone_record("skin", {"skinId": 10901, "skillDataList": [{"skillId": 1090101, "skillMotion": "S1"}]}, 10901, 10993,
                                    skill_ids=ids)
        self.assertEqual(skin, {"skinId": 10993, "skillDataList": [{"skillId": 1099301, "skillMotion": "S1"}]})


class NewRecords(unittest.TestCase):
    """helpers.new_records: a fight's enemies of its own, copies of the game's."""

    RECS = [{"id": 70070, "appearance": "90070_TCorpAppearance", "hp": {"defaultStat": 67}, "passiveSet": {"passiveIdList": [1]}},
            {"id": 90088, "appearance": "90088_Fishman_CruiseAppearance", "hp": "{'defaultStat': 55}", "passiveSet": "{'passiveIdList': [2]}"}]

    def test_a_new_enemy_is_a_copy_of_its_base_with_its_edits_and_the_base_is_untouched(self):
        from limbus_skins import helpers
        recs = copy.deepcopy(self.RECS)
        out = helpers.new_records("enemy", recs, {98801: {"=clone": 70070, "hp": {"defaultStat": 300}, "+passives": [817402]},
                                                  70070: {"hp": {"defaultStat": 1}}})
        self.assertEqual(out, [{"id": 98801, "appearance": "90070_TCorpAppearance", "hp": {"defaultStat": 300},
                                "passiveSet": {"passiveIdList": [1, 817402]}}])
        self.assertEqual(recs, self.RECS)

    def test_a_rule_edits_every_record_that_has_the_field_and_mixes_with_new_ones(self):
        # all-sinners: {"*": {"participantInfo.max": 12}} next to "=clone" records in one table
        from limbus_skins import helpers
        recs = [{"id": 1, "participantInfo": {"min": 1, "max": 5}}, {"id": 2, "participantInfo": "{'min': 1, 'max': 7}"},
                {"id": 3, "waveList": []}]
        edits = {helpers.EVERY: {"participantInfo.max": 12}, 9: {"=clone": 1}}
        self.assertEqual([r["id"] for r in helpers.new_records("battle-story", recs, edits)], [9])
        rule = edits[helpers.EVERY]
        for r in recs:                                       # as rewrite_static's edit() applies it
            fields = {k: v for k, v in rule.items() if isinstance(helpers.lit(r.get(k.split(".")[0]) or None), dict)}
            helpers.set_fields(r, fields)
        self.assertEqual(recs[0]["participantInfo"], {"min": 1, "max": 12})
        self.assertEqual(recs[1]["participantInfo"], "{'min': 1, 'max': 12}")
        self.assertNotIn("participantInfo", recs[2])

    def test_a_field_kept_as_text_stays_text(self):
        from limbus_skins import helpers
        out = helpers.new_records("enemy", copy.deepcopy(self.RECS), {98802: {"=clone": 90088, "+passives": [817402]}})
        self.assertEqual(out[0]["passiveSet"], "{'passiveIdList': [2, 817402]}")
        self.assertEqual(out[0]["id"], 98802)

    def test_a_dropped_field_is_taken_out(self):
        # Roland on Rien Yi Sang: his copy goes without Rien's battle script (no mask, no counter)
        from limbus_skins import helpers
        rec = {"id": 10151, "unitScriptID": 10115, "appearance": "10115_X"}
        helpers.set_fields(rec, {"unitScriptID": helpers.DROP, "appearance": "10151_RolandAppearance"})
        self.assertEqual(rec, {"id": 10151, "appearance": "10151_RolandAppearance"})
        helpers.set_fields(rec, {"unitScriptID": helpers.DROP})               # not there: nothing to take
        self.assertNotIn("unitScriptID", rec)

    def test_a_field_inside_a_field_is_set_and_the_rest_of_it_kept(self):
        from limbus_skins import helpers
        rec = {"id": 18, "daysofweek": ["FRI", "SAT", "SUN"], "uiConfig": {"tabLabel": "FRI\nSAT", "title": "mainui_exp_dungeon_18_title"}}
        helpers.set_fields(rec, {"daysofweek": ["MON", "SUN"], "uiConfig.tabLabel": "TWI\nLIGHT"})
        self.assertEqual(rec, {"id": 18, "daysofweek": ["MON", "SUN"],
                               "uiConfig": {"tabLabel": "TWI\nLIGHT", "title": "mainui_exp_dungeon_18_title"}})
        text = {"id": 1, "uiConfig": "{'tabLabel': 'FRI', 'title': 't'}"}            # kept as text: stays text
        helpers.set_fields(text, {"uiConfig.tabLabel": "X"})
        self.assertEqual(text["uiConfig"], "{'tabLabel': 'X', 'title': 't'}")
        for bad in ({"nothing.tabLabel": "X"}, {"id.x": 1}, {"uiConfig.a.b": 1}):
            with self.assertRaises(ValueError, msg=str(bad)):
                helpers.set_fields({"id": 1, "uiConfig": {"tabLabel": "FRI"}}, bad)

    def test_twilight_is_open_every_day(self):
        from limbus_skins import build
        t = build.catalog()["twilight"]
        stage = next(iter(t["records"]["battle-exp-dungeon"]))
        self.assertEqual(set(t["records"]["exp-dungeon"]), {stage})                  # the stage it rewrites, no other
        self.assertEqual(sorted(t["records"]["exp-dungeon"][stage]["daysofweek"]),
                         sorted(["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"]))  # the game opens it FRI, SAT, SUN only
        self.assertEqual(t["music"]["dungeon"], int(stage))

    def test_a_base_kept_in_another_file_is_that_files_and_a_taken_id_is_refused(self):
        from limbus_skins import helpers
        self.assertEqual(helpers.new_records("enemy", copy.deepcopy(self.RECS), {98803: {"=clone": 71007}}), [])
        with self.assertRaises(ValueError):
            helpers.new_records("enemy", copy.deepcopy(self.RECS), {90088: {"=clone": 70070}})

    def test_twilights_birds_are_enemies_of_their_own(self):
        from limbus_skins import build
        t = build.catalog()["twilight"]
        new = {int(i): f for i, f in t["records"]["enemy"].items()}
        self.assertTrue(all("=clone" in f for f in new.values()))       # no enemy of the game's is changed
        staged = {u["unitID"] for w in t["records"]["battle-exp-dungeon"]["18"]["waveList"] for u in w["unitList"]}
        self.assertEqual(staged, set(new))
        cast = {l["unit"] for l in t["story"] if l["when"] in ("half", "one")}
        self.assertEqual(cast, {i for i, f in new.items() if 817402 in f.get("+passives", [])})   # who can't die: who the story waits for
        self.assertEqual(set(map(int, t["enemy_names"])), set(new))

    def test_every_fight_has_a_stage_of_its_own_and_enemies_of_its_own(self):
        # friend, 2026-11-18: "build a nothing there and whitenight boss and also improve the apocalypse bird boss"
        from limbus_skins import build
        sk = build.catalog()
        fights = {k: s for k, s in sk.items() if s["kind"] == "fight"}
        self.assertLessEqual({"twilight", "nothing-there", "whitenight"}, set(fights))
        stages, enemies = {}, {}
        for k, s in fights.items():
            for st in s["records"]["battle-exp-dungeon"]:
                self.assertNotIn(st, stages, f"{k} and {stages.get(st)} rewrite one stage")
                stages[st] = k
                self.assertEqual(set(s["records"]["exp-dungeon"]), {st})
            for e in s["records"]["enemy"]:
                self.assertNotIn(e, enemies, f"{k} and {enemies.get(e)} make one enemy")
                enemies[e] = k
            for e, kit in (s.get("kits") or {}).items():
                self.assertIn(e, s["records"]["enemy"], f"{k}: a kit for an enemy it doesn't make")
                self.assertLessEqual(set(kit.get("pages") or {}), set(kit.get("moves") or {}), k)
            for app, body in (s.get("bodies") or {}).items():          # one body redrawn by one fight
                others = [x for x, o in fights.items() if x != k and app in (o.get("bodies") or {})]
                self.assertEqual(others, [], f"{k}: {app}")

    def test_rien_fights_any_team(self):
        # friend, 12-16: "a custom rien boss with was it worth it playing ... you dont have to bring in ryoshu"
        from limbus_skins import build
        s = build.catalog()["rien-boss"]
        st = s["records"]["battle-exp-dungeon"]["1"]
        self.assertEqual([u["unitID"] for w in st["waveList"] for u in w["unitList"]], [1380])   # the Mirror Dungeon's Rien
        self.assertEqual(st["stageScriptList"], ["10950Mirror"])        # 10950's own script reaches for Ryoshu
        self.assertEqual(st["stageType"], "Abnormality")
        self.assertNotIn("restrict-participation", s["records"])
        self.assertEqual((s["music"]["dungeon"], s["music"]["file"]), (1, "twilight-1.ogg"))
        self.assertTrue(build.has_folder(s))                            # music alone: its manifest carries the song
        self.assertFalse(build.has_folder({"records": {}}))

    def test_an_enemys_pattern_reaches_for_its_own_copies(self):
        # Twilight's birds kept their donors' patterns: a turn reached for skills they no longer had
        from limbus_skins import helpers
        pat = str([{"slotList": [{"skillParentList": [{"skillChildList": [{"skillID": 9007001, "chance": 1},
                                                                          {"skillID": -1, "chance": 1}]}]}]}])
        out = helpers.remap_pattern(pat, {9007001: 9880191})
        self.assertIsInstance(out, str)                                        # kept as the text it was
        kids = helpers.lit(out)[0]["slotList"][0]["skillParentList"][0]["skillChildList"]
        self.assertEqual([c["skillID"] for c in kids], [9880191, -1])          # an empty slot stays empty
        with self.assertRaises(ValueError):
            helpers.remap_pattern(pat, {})                                     # a skill it wouldn't have: refused
        self.assertIsNone(helpers.remap_pattern(None, {}))

    def test_a_fights_enemies_get_their_own_skills_and_pages(self):
        # the kits of the fights, built against a stand-in game: own skill ids, the moves' coins, words and pages
        from limbus_skins import build, helpers
        sk = build.catalog()
        for key in ("nothing-there", "whitenight", "twilight"):
            s = sk[key]
            for e, kit in s["kits"].items():
                base = s["records"]["enemy"][e]["=clone"]
                for n, page in (kit.get("pages") or {}).items():
                    self.assertTrue(re.fullmatch(r"[A-Za-z0-9_]{1,60}", page), page)
                    self.assertTrue(os.path.isfile(os.path.join(os.path.dirname(build.__file__), "data", "art", "pages", page + ".png"))
                                    or not os.path.isdir(os.path.join(os.path.dirname(build.__file__), "data", "art", "pages")), page)
                for n, m in kit["moves"].items():
                    self.assertIn(m["attributeType"], helpers.SINS, (key, e, n))
                    self.assertTrue(n == "defense" or m["atkType"] in helpers.ATK, (key, e, n))
                self.assertTrue(base, (key, e))

    def test_a_page_burns_away_to_nothing(self):
        from PIL import Image
        from limbus_skins import pages
        art = Image.new("RGB", (410, 310), (200, 30, 30))
        face = pages.face(art, "SCARLET")
        frames = pages.burn(face)
        self.assertEqual(len(frames), pages.FRAMES)
        self.assertTrue(all(f.size == frames[0].size for f in frames))
        alpha = [sum(f.getchannel("A").getdata()) for f in frames]
        self.assertEqual(alpha[0], max(alpha))                               # whole first
        self.assertLess(alpha[-1], alpha[0] * 0.03)                          # then nearly nothing but embers
        self.assertTrue(all(b <= a * 1.02 for a, b in zip(alpha[1:], alpha[2:])), alpha)   # less of it each frame
        with tempfile.TemporaryDirectory() as tmp:                           # written as the patch reads it
            from limbus_skins import build
            lines = build.page_frames({"_pages": {9880701: ("no_such_art", "VIOLET")}}, tmp)
            self.assertEqual(lines, [])                                      # art not shipped: no page, no failure
            with self.assertRaises(ValueError):
                build.page_frames({"_pages": {9880701: ("../x", "VIOLET")}}, tmp)

    def test_a_page_comes_from_the_wheel_else_the_players_own_ruina(self):
        from PIL import Image
        from limbus_skins import build, lor
        with tempfile.TemporaryDirectory() as tmp:
            art = Image.new("RGBA", (410, 310), (90, 90, 90, 255))
            with mock.patch.object(lor, "card_art", return_value={"Roland9": art}) as ruina:
                found = build.page_art(["ApocalypseBird_Atk", "Roland9", "Nobody"], tmp)
                self.assertEqual(ruina.call_args[0][0], ["Roland9", "Nobody"])   # only what the wheel lacks
            kept = os.path.join(tmp, "art", "pages", "Roland9.png")
            self.assertEqual(found["Roland9"], kept)
            self.assertNotIn("Nobody", found)
            self.assertTrue(os.path.isfile(kept))
            with mock.patch.object(lor, "card_art", side_effect=AssertionError("read again")):
                self.assertEqual(build.page_art(["Roland9"], tmp), {"Roland9": kept})   # kept: Ruina isn't read again
            lines = build.page_frames({"_pages": {1013001: ("Roland9", "CRIMSON")}}, tmp, tmp)
            self.assertEqual(lines, [{"skill": 1013001, "frames": 6, "stem": "page-1013001"}])
        self.assertEqual(build.page_art(["Roland9"]), {})                    # no data dir: the wheel's alone

    def test_a_story_line_that_isnt_one_is_refused(self):
        from limbus_skins import build
        for line in ({"when": "later", "picture": "a"}, {"when": "half", "picture": "a"}, {"when": "start", "unit": 5, "picture": "a"},
                     {"when": "start", "picture": "../a"}, {"when": "start", "picture": "no-such-picture"}):
            with self.assertRaises(ValueError, msg=str(line)), tempfile.TemporaryDirectory() as tmp:
                build.story_pictures({"key": "twilight", "story": [line]}, tmp)
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(build.story_pictures({"key": "twilight"}, tmp), [])
            self.assertEqual(os.listdir(tmp), [])


class ClientPatch(unittest.TestCase):
    """limbus_skins.client: the client patch's settings for what was swapped in."""
    INI = "[myosotis]\ntoken=my-save\nserver=http://127.0.0.1:3000/\nlog_level=1\n"
    TEXTS = {"1041001": {"name": "Level Slash", "desc": "", "flavor": "line one\nline two",
                         "coins": ["[OnSucceedAttack] Inflict 3 [Laceration]", ""]},
             "1041005": {"desc": "a\ttab and a back\\slash", "flavor": "", "coins": []}}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = os.path.join(self.tmp.name, "data")
        for key, man in (("helpers", {"green_skills": [9], "skill_texts": self.TEXTS, "identities": [
                              {"id": 10999, "base": 10917, "folder": 10911, "name": "Dulcinea"},
                              {"id": 10895, "base": 10808, "folder": 10808, "name": "Captain\tAhab"},
                              {"id": "x", "folder": 1}, {"id": 10799, "base": 10710}]}),
                         ("greencliff", {"shift": {"from": "10701_", "to": "10710_Heathclif_WHuntAppearance", "hp": 50, "skill": 1070103}}),
                         ("other", {"shift": {"from": "A_Appearance", "to": "B_Appearance", "hp": 30}}),
                         ("broken", {"shift": {"from": "x y", "to": "B", "hp": 300}})):
            os.makedirs(os.path.join(self.data, "built", key))
            with open(os.path.join(self.data, "built", key, "manifest.json"), "w") as f:
                json.dump(man, f)
        self.pkg = os.path.join(self.tmp.name, "LimbusPrivateServer")
        for d in ("client", "join"):
            os.makedirs(os.path.join(self.pkg, d))
            with open(os.path.join(self.pkg, d, "myosotis.ini"), "w", newline="") as f:
                f.write(self.INI if d == "client" else self.INI.replace("\n", "\r\n"))
        self.client = os.path.join(self.pkg, "client")

    def tearDown(self):
        self.tmp.cleanup()

    def applied(self, *mods):
        with open(os.path.join(self.data, "session.json"), "w") as f:
            json.dump({"files": [], "folders": [], "mods": list(mods)}, f)

    def read(self, *parts):
        with open(os.path.join(self.pkg, *parts), encoding="utf-8", newline="") as f:
            return f.read()

    def test_skilltext_has_a_line_per_field_in_the_patchs_format(self):
        from limbus_skins import client
        self.assertEqual(client.skilltext_file(self.TEXTS).splitlines(), [
            "1041001\tname\tLevel Slash", "1041001\tdesc\t", "1041001\tflavor\tline one\\nline two",
            "1041001\tcoin1\t[OnSucceedAttack] Inflict 3 [Laceration]", "1041001\tcoin2\t",
            "1041005\tdesc\ta\\ttab and a back\\\\slash", "1041005\tflavor\t"])
        self.assertEqual(client.skilltext_file({}), "")

    def test_a_key_is_replaced_in_place_or_added_to_the_section(self):
        from limbus_skins import client
        once = client.set_key(self.INI, "green_coin_skills", "1")
        twice = client.set_key(once, "green_coin_skills", "2,3")
        self.assertEqual(twice.count("green_coin_skills="), 1)
        self.assertIn("green_coin_skills=2,3\n", twice)
        self.assertTrue(twice.startswith("[myosotis]\ntoken=my-save\n"))
        self.assertIn("hp_shift=x\r\n", client.set_key(self.INI.replace("\n", "\r\n"), "hp_shift", "x"))

    def test_a_skill_of_ten_coins_has_a_line_for_each(self):
        from limbus_skins import client
        lines = client.skilltext_file({"1015325": {"coins": [str(n) for n in range(1, 12)]}}).splitlines()
        self.assertEqual((len(lines), lines[-1]), (10, "1015325\tcoin10\t10"))

    def test_an_identitys_own_passives_and_buffs_get_their_words_and_its_kit(self):
        from limbus_skins import client
        man = os.path.join(self.data, "built", "helpers", "manifest.json")
        with open(man, encoding="utf-8") as f:
            m = json.load(f)
        me = "rustybob"
        m["skins"] = [me]
        m["words"] = [[me, "passive", "1015301", "desc", "one\ntwo"], [me, "buf", "Fog", "name", "Green\tFog"],
                      ["gone", "buf", "Fog", "name", "x"], [me, "node", "1", "title", "x"], [me, "buf", "../a", "name", "x"],
                      [me, "buf", "Fog", "id", "x"]]
        m["kits"] = {me: {"mark": "Fog", "crit": 0.25}, "gone": {"mark": "Fog"}}
        with open(man, "w", encoding="utf-8") as f:
            json.dump(m, f)
        self.applied("helpers")
        client.configure(self.client, self.data)
        self.assertEqual(self.read("client", "stagetext.txt"), "passive\t1015301\tdesc\tone\\ntwo\nbuf\tFog\tname\tGreen Fog\n")
        self.assertEqual(self.read("client", "kit.txt"), "mark=Fog crit=0.25\n")
        client.configure(self.client, self.data, on=False)
        self.assertEqual((self.read("client", "stagetext.txt"), self.read("client", "kit.txt")), ("", ""))
        m["kits"] = {me: {"mark": "Fog\nmark=B"}}           # never a second line of its own
        with open(man, "w", encoding="utf-8") as f:
            json.dump(m, f)
        self.assertEqual(client.kit_file(self.data, {me}), "")

    def test_configure_sets_what_was_applied_and_off_clears_it(self):
        from limbus_skins import client
        self.applied("helpers", "greencliff", "broken")
        client.configure(self.client, self.data)
        ini = self.read("client", "myosotis.ini")
        self.assertIn("green_coin_skills=9\n", ini)
        self.assertIn("hp_shift=10701_>10710_Heathclif_WHuntAppearance@50,10701_>10710_Heathclif_WHuntAppearance#1070103\n", ini)
        self.assertIn("1041001\tname\tLevel Slash\n", self.read("client", "skilltext.txt"))
        self.assertEqual(self.read("client", "allies.txt"), "10799\t10710\t\n10895\t10808\tCaptain\\tAhab\n10999\t10911\tDulcinea\n")
        client.configure(self.client, self.data, on=False)
        ini = self.read("client", "myosotis.ini")
        self.assertIn("green_coin_skills=\n", ini)
        self.assertIn("hp_shift=\n", ini)
        self.assertEqual(self.read("client", "skilltext.txt"), "")
        self.assertEqual(self.read("client", "allies.txt"), "")          # no ally borrows a card once it's over
        self.assertEqual(os.listdir(os.path.join(self.client, "covers")), [])

    def test_the_patch_gets_each_identitys_title_and_its_folders_own_text(self):
        from limbus_skins import client
        with open(os.path.join(self.data, "built", "helpers", "manifest.json")) as f:
            man = json.load(f)
        man["identities"][0].update(title="The Princess of\nLa Manchaland", folder_title="Thumb\nCapo", folder_name="Rodion")
        with open(os.path.join(self.data, "built", "helpers", "manifest.json"), "w") as f:
            json.dump(man, f)
        with open(os.path.join(self.data, "built", "names.json"), "w") as f:
            json.dump({"names": [{"skin": "greencliff", "identity": 10701, "name": "Greencliff", "title": "",
                                  "folder_title": "LCB\nSinner", "folder_name": "Heathcliff"}]}, f)
        self.applied("helpers", "greencliff")
        client.configure(self.client, self.data)
        self.assertEqual(self.read("client", "allynames.txt"),
                         "10701\tLCB\\nSinner\tHeathcliff\t\n"
                         "10999\tThumb\\nCapo\tRodion\tThe Princess of\\nLa Manchaland\n")
        self.assertIn("10999\t10911\tDulcinea\n", self.read("client", "allies.txt"))   # unchanged for an older patch
        client.configure(self.client, self.data, on=False)
        self.assertEqual(self.read("client", "allynames.txt"), "")

    def test_a_fights_music_goes_beside_the_patch_only_from_this_machine(self):
        from limbus_skins import client
        os.makedirs(os.path.join(self.data, "built", "twilight"))
        with open(os.path.join(self.data, "built", "twilight", "manifest.json"), "w") as f:
            json.dump({"kind": "fight", "skins": ["twilight"], "files": [],
                       "music": {"request": "EnterExpDungeon", "dungeon": 18, "file": "twilight.ogg"}}, f)
        os.makedirs(os.path.join(self.data, "built", "quiet"))
        with open(os.path.join(self.data, "built", "quiet", "manifest.json"), "w") as f:
            json.dump({"kind": "fight", "skins": ["quiet"], "files": [],
                       "music": {"request": "EnterExpDungeon", "dungeon": 17, "file": "nobody-has-it.ogg"}}, f)
        os.makedirs(os.path.join(self.data, "music"))
        with open(os.path.join(self.data, "music", "twilight.ogg"), "wb") as f:
            f.write(b"OggS song")
        self.applied("twilight", "quiet")
        client.configure(self.client, self.data)
        self.assertEqual(self.read("client", "fights.txt"), "EnterExpDungeon\t18\tmusic\\twilight.ogg\n")
        self.assertEqual(os.listdir(os.path.join(self.client, "music")), ["twilight.ogg"])
        client.configure(self.client, self.data, on=False)
        self.assertEqual(self.read("client", "fights.txt"), "")
        self.assertEqual(os.listdir(os.path.join(self.client, "music")), [])

    def test_a_fight_with_a_second_phase_names_its_second_track(self):
        from limbus_skins import client
        os.makedirs(os.path.join(self.data, "built", "twilight"))
        os.makedirs(os.path.join(self.data, "music"))
        for name in ("twilight-1.ogg", "twilight-2.ogg"):
            with open(os.path.join(self.data, "music", name), "wb") as f:
                f.write(b"OggS")

        def built(second):
            with open(os.path.join(self.data, "built", "twilight", "manifest.json"), "w") as f:
                json.dump({"kind": "fight", "skins": ["twilight"], "files": [],
                           "music": {"request": "EnterExpDungeon", "dungeon": 18, "file": "twilight-1.ogg", "second": second}}, f)
            self.applied("twilight")
            client.configure(self.client, self.data)
            return self.read("client", "fights.txt"), sorted(os.listdir(os.path.join(self.client, "music")))
        self.assertEqual(built({"file": "twilight-2.ogg", "at": 182000}),
                         ("EnterExpDungeon\t18\tmusic\\twilight-1.ogg\tmusic\\twilight-2.ogg\t182000\n", ["twilight-1.ogg", "twilight-2.ogg"]))
        for bad in ({"file": "not-here.ogg", "at": 5}, {"file": "../x.ogg"}, {"file": "twilight-2.ogg", "at": "soon"}, "junk"):
            self.assertEqual(built(bad), ("EnterExpDungeon\t18\tmusic\\twilight-1.ogg\n", ["twilight-1.ogg"]), bad)

    def test_a_fights_story_and_its_enemies_names_go_beside_the_patch(self):
        from limbus_skins import client
        story = os.path.join(self.data, "built", "twilight", "story")
        os.makedirs(story)
        for name in ("twilight-forest.pic", "twilight-big.pic"):
            with open(os.path.join(story, name), "wb") as f:
                f.write(b"LSR4")
        with open(os.path.join(self.data, "built", "twilight", "manifest.json"), "w") as f:
            json.dump({"kind": "fight", "skins": ["twilight"], "files": [],
                       "enemy_names": {"98801": "Big  Bird", "x": "Nobody", "98802": "", "98803": 5},
                       "story": [{"when": "start", "unit": 0, "file": "twilight-forest.pic"},
                                 {"when": "half", "unit": 98801, "file": "twilight-big.pic"},
                                 {"when": "one", "unit": 98801, "file": "not-built.pic"},
                                 {"when": "one", "unit": 0, "file": "twilight-big.pic"},
                                 {"when": "fuse", "unit": 7, "file": "twilight-big.pic"},
                                 {"when": "later", "unit": 0, "file": "twilight-big.pic"},
                                 {"when": "half", "unit": 98801, "file": "..\\myosotis.ini"}, "junk"]}, f)
        self.applied("twilight")
        client.configure(self.client, self.data)
        self.assertEqual(self.read("client", "story.txt"),
                         "start\t0\tstory\\twilight-forest.pic\ttwilight\nhalf\t98801\tstory\\twilight-big.pic\ttwilight\n")
        self.assertEqual(sorted(os.listdir(os.path.join(self.client, "story"))), ["twilight-big.pic", "twilight-forest.pic"])
        self.assertEqual(self.read("client", "enemies.txt"), "88801\tBig Bird\n98801\tBig Bird\n")   # and focused
        self.applied()                                   # the fight off: nothing of it stays
        client.configure(self.client, self.data)
        self.assertEqual(self.read("client", "story.txt"), "")
        self.assertEqual(self.read("client", "enemies.txt"), "")
        self.assertEqual(os.listdir(os.path.join(self.client, "story")), [])

    def test_an_identitys_burning_pages_go_beside_the_patch_while_it_is_live(self):
        from limbus_skins import client
        story = os.path.join(self.data, "built", "helpers", "story")
        os.makedirs(story)
        for sid in (1013001, 1013102):
            for k in range(2):
                with open(os.path.join(story, f"page-{sid}-{k}.pic"), "wb") as f:
                    f.write(b"LSD5")
        with open(os.path.join(self.data, "built", "helpers", "manifest.json"), "w") as f:
            json.dump({"skins": ["roland-ruina"], "pages": [
                {"skin": "roland-ruina", "skill": 1013001, "frames": 2, "stem": "page-1013001"},
                {"skin": "someone-else", "skill": 1013102, "frames": 2, "stem": "page-1013102"}, "junk"]}, f)
        self.applied("helpers")
        client.configure(self.client, self.data)
        self.assertEqual(self.read("client", "cards.txt"), "1013001\t2\tstory\\page-1013001\n")
        self.assertEqual(sorted(os.listdir(os.path.join(self.client, "story"))), ["page-1013001-0.pic", "page-1013001-1.pic"])
        self.applied()
        client.configure(self.client, self.data)
        self.assertEqual(self.read("client", "cards.txt"), "")

    def test_a_fights_burning_pages_go_beside_the_patch(self):
        from limbus_skins import client
        story = os.path.join(self.data, "built", "whitenight", "story")
        os.makedirs(story)
        for k in range(3):
            with open(os.path.join(story, f"page-9880701-{k}.pic"), "wb") as f:
                f.write(b"LSD5")
        with open(os.path.join(story, "page-9880702-0.pic"), "wb") as f:
            f.write(b"LSD5")
        with open(os.path.join(self.data, "built", "whitenight", "manifest.json"), "w") as f:
            json.dump({"kind": "fight", "skins": ["whitenight"], "files": [],
                       "pages": [{"skill": 9880701, "frames": 3, "stem": "page-9880701"},
                                 {"skill": 9880702, "frames": 2, "stem": "page-9880702"},     # a frame missing
                                 {"skill": 9880703, "frames": 1, "stem": "..\\myosotis"},
                                 {"skill": "x", "frames": 1, "stem": "page-1"}, "junk"]}, f)
        self.applied("whitenight")
        client.configure(self.client, self.data)
        self.assertEqual(self.read("client", "cards.txt"), "9880701\t3\tstory\\page-9880701\n")
        self.assertEqual(sorted(os.listdir(os.path.join(self.client, "story"))),
                         ["page-9880701-0.pic", "page-9880701-1.pic", "page-9880701-2.pic"])
        self.applied()
        client.configure(self.client, self.data)
        self.assertEqual(self.read("client", "cards.txt"), "")
        self.assertEqual(os.listdir(os.path.join(self.client, "story")), [])

    def test_a_fights_boss_entrances_go_beside_the_patch(self):
        from limbus_skins import client
        story = os.path.join(self.data, "built", "whitenight", "story")
        os.makedirs(story)
        with open(os.path.join(story, "intro-98807.pic"), "wb") as f:
            f.write(b"LSR4")
        with open(os.path.join(self.data, "built", "whitenight", "manifest.json"), "w") as f:
            json.dump({"kind": "fight", "skins": ["whitenight"], "files": [],
                       "intros": [{"unit": 98807, "file": "intro-98807.pic"}, {"unit": 5, "file": "intro-5.pic"},
                                  {"unit": 6, "file": "..\\myosotis.ini"}, "junk"]}, f)
        self.applied("whitenight")
        client.configure(self.client, self.data)
        self.assertEqual(self.read("client", "intros.txt"), "98807\tstory\\intro-98807.pic\n")
        self.assertEqual(os.listdir(os.path.join(self.client, "story")), ["intro-98807.pic"])
        self.applied()
        client.configure(self.client, self.data)
        self.assertEqual(self.read("client", "intros.txt"), "")

    def test_a_body_with_no_death_dies_as_its_sinner_while_its_skin_is_in_the_session(self):
        from limbus_skins import client
        with open(os.path.join(self.data, "built", "helpers", "manifest.json")) as f:
            man = json.load(f)
        man["skins"] = ["kim-id", "whole-id"]
        man["deaths"] = {"kim-id": {"from": "400040_LCD_KimSatGatAppearance", "to": "10501_Meursault_BaseAppearance"},
                         "gone-id": {"from": "X_Appearance", "to": "10101_Yisang_BaseAppearance"},   # not this session
                         "odd-id": {"from": "x y", "to": "B"}, "same-id": {"from": "A", "to": "A"}}
        with open(os.path.join(self.data, "built", "helpers", "manifest.json"), "w") as f:
            json.dump(man, f)
        self.applied("helpers", "greencliff")
        client.configure(self.client, self.data)
        ini = self.read("client", "myosotis.ini")
        self.assertIn("hp_shift=10701_>10710_Heathclif_WHuntAppearance@50,10701_>10710_Heathclif_WHuntAppearance#1070103,"
                      "400040_LCD_KimSatGatAppearance>10501_Meursault_BaseAppearance!\n", ini)
        self.applied("greencliff")                                       # helpers not swapped in: no deaths
        client.configure(self.client, self.data)
        self.assertNotIn("!", self.read("client", "myosotis.ini").split("hp_shift=")[1].splitlines()[0])

    def test_a_skin_that_makes_an_identity_someone_else_shows_that_characters_name(self):
        from limbus_skins import client
        with open(os.path.join(self.data, "built", "names.json"), "w") as f:
            json.dump({"names": [{"skin": "greencliff", "identity": 10701, "name": "Greencliff"},
                                 {"skin": "matthias", "identity": 11109, "name": "The Middle Nursefather Matthias"},
                                 {"skin": "greencliff", "identity": "x", "name": "bad"}, {"skin": "greencliff", "identity": 5, "name": " "}]}, f)
        self.applied("helpers", "greencliff")                            # matthias isn't in this session
        client.configure(self.client, self.data)
        allies = self.read("client", "allies.txt")
        self.assertIn("10701\t10701\tGreencliff\n", allies)
        self.assertNotIn("11109", allies)
        self.assertIn("10999\t10911\tDulcinea\n", allies)                # an ally keeps its own name

    def test_an_allys_cover_goes_beside_the_patch_for_the_session(self):
        from limbus_skins import client
        pics = os.path.join(self.data, "built", "ahab-id.cover", "pics")
        os.makedirs(pics)
        with open(os.path.join(self.data, "built", "ahab-id.cover", "manifest.json"), "w") as f:
            json.dump({"kind": "cover", "identity": 10895, "files": ["10895_normal.dxt"]}, f)
        with open(os.path.join(pics, "10895_normal.dxt"), "wb") as f:
            f.write(b"jpg")
        self.applied("helpers")
        client.configure(self.client, self.data)
        self.assertEqual(self.read("client", "covers", "10895_normal.dxt"), "jpg")
        self.applied("greencliff")                                       # helpers not swapped in: no allies
        client.configure(self.client, self.data)
        self.assertEqual(os.listdir(os.path.join(self.client, "covers")), [])

    def test_the_title_pictures_go_beside_the_patch_and_leave_with_the_session(self):
        from PIL import Image
        from limbus_skins import client, title
        pic = os.path.join(self.tmp.name, "wide.png")
        Image.new("RGB", (3000, 1000), (40, 90, 40)).save(pic)
        title.save(pic, self.data)
        client.configure(self.client, self.data)
        self.assertEqual(os.listdir(os.path.join(self.client, "title")), ["background.dxt"])
        client.configure(self.client, self.data, on=False)
        self.assertEqual(os.listdir(os.path.join(self.client, "title")), [])

    def pfp(self, key, identity, body):
        d = os.path.join(self.data, "built", key + ".cover")
        os.makedirs(os.path.join(d, "pics"))
        name = f"{identity}_normal_profile.dxt"
        with open(os.path.join(d, "manifest.json"), "w") as f:
            json.dump({"kind": "cover", "pfp": True, "skins": [key], "identity": identity, "files": [name]}, f)
        with open(os.path.join(d, "pics", name), "wb") as f:
            f.write(body)

    def test_a_skins_pfp_is_shown_for_its_identity_only_while_that_skin_is_on(self):
        from limbus_skins import client
        self.pfp("red", 10101, b"red")
        self.pfp("blue", 10101, b"blue")                 # another skin of the same identity, off
        self.pfp("queen", 10312, b"queen")               # a helper skin: in the helpers build
        with open(os.path.join(self.data, "built", "helpers", "manifest.json")) as f:
            man = json.load(f)
        man["skins"] = ["queen"]
        with open(os.path.join(self.data, "built", "helpers", "manifest.json"), "w") as f:
            json.dump(man, f)
        self.applied("red")
        client.configure(self.client, self.data)
        self.assertEqual(self.read("client", "allies.txt"), "10101\t10101\t\n")   # no name: the game's stays
        self.assertEqual(sorted(os.listdir(os.path.join(self.client, "covers"))), ["10101_normal_profile.dxt"])
        self.assertEqual(self.read("client", "covers", "10101_normal_profile.dxt"), "red")
        self.applied("blue", "helpers")
        client.configure(self.client, self.data)
        allies = self.read("client", "allies.txt").splitlines()
        self.assertIn("10101\t10101\t", allies)
        self.assertIn("10312\t10312\t", allies)
        self.assertIn("10999\t10911\tDulcinea", allies)                          # the allies, as before
        self.assertEqual(self.read("client", "covers", "10101_normal_profile.dxt"), "blue")
        self.assertEqual(self.read("client", "covers", "10312_normal_profile.dxt"), "queen")
        client.configure(self.client, self.data, on=False)
        self.assertEqual(self.read("client", "allies.txt"), "")
        self.assertEqual(os.listdir(os.path.join(self.client, "covers")), [])

    def test_a_helpers_build_counts_only_when_it_was_swapped_in(self):
        from limbus_skins import client
        self.applied("greencliff")                     # helpers skipped (the game updated since it was built)
        client.configure(self.client, self.data)
        self.assertIn("green_coin_skills=\n", self.read("client", "myosotis.ini"))
        self.assertEqual(self.read("client", "skilltext.txt"), "")
        os.remove(os.path.join(self.data, "session.json"))      # no session at all
        client.configure(self.client, self.data)
        self.assertIn("hp_shift=\n", self.read("client", "myosotis.ini"))

    def test_the_client_folders_of_a_package_are_found_beside_its_launcher(self):
        from limbus_skins import client
        play = os.path.join(self.pkg, "play.sh")
        open(play, "w").close()
        self.assertEqual(client.folders_beside(play), [os.path.join(self.pkg, "client"), os.path.join(self.pkg, "join")])
        self.assertEqual(client.folders_beside(os.path.join(self.pkg, "not-a-file")), [])   # a command on PATH, say
        os.remove(os.path.join(self.pkg, "join", "myosotis.ini"))
        self.assertEqual(client.folders_beside(play), [os.path.join(self.pkg, "client")])

    def test_configure_leaves_a_folder_without_the_patch_alone(self):
        from limbus_skins import client
        empty = os.path.join(self.tmp.name, "empty")
        os.makedirs(empty)
        self.assertFalse(client.configure(empty, self.data))
        self.assertEqual(os.listdir(empty), [])


    def test_a_boss_body_needs_a_client_patch_with_bossbodypatch(self):
        from limbus_skins import client
        self.assertFalse(client.wears_bosses(self.client))                    # no DLL
        with open(os.path.join(self.client, "myosotis.dll"), "wb") as f:
            f.write(b"MZ...skilltext...hpshift...")                           # build 5
        self.assertFalse(client.wears_bosses(self.client))
        with open(os.path.join(self.client, "myosotis.dll"), "wb") as f:
            f.write(b"MZ...hpshift...bossbody...")
        self.assertTrue(client.wears_bosses(self.client))

class BlackCoins(unittest.TestCase):
    def test_black_coins_outrank_every_coin_of_the_games_and_lose_their_super_coin(self):
        from limbus_skins import helpers
        data = [{"coinList": [{"scale": 3}, {"scale": 3, "grade": 2, "color": "GREY",
                                             "abilityScriptList": [{"scriptName": "SuperCoin"}, {"scriptName": "X"}]}]},
                {"defaultValue": 4}]
        helpers.black_coins(data)
        coins = data[0]["coinList"]
        self.assertEqual([c["grade"] for c in coins], [helpers.BLACK_GRADE] * 2)
        self.assertGreater(helpers.BLACK_GRADE, 2)                        # above a super coin
        self.assertNotIn("color", coins[1])
        self.assertEqual(coins[1]["abilityScriptList"], [{"scriptName": "X"}])
        self.assertEqual(data[1], {"defaultValue": 4})                    # a level without coins is left


class FightVoices(unittest.TestCase):
    def test_a_recorded_line_is_said_at_its_moment_and_a_missing_one_stays_quiet(self):
        from limbus_skins import build, client
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "voices", "fight"))
            with open(os.path.join(tmp, "voices", "fight", "argalia-greet.ogg"), "wb") as f:
                f.write(b"OggS")
            out = os.path.join(tmp, "built", "blue")
            s = {"key": "blue", "story": [{"when": "enter", "unit": 98810, "voice": "argalia-greet"},
                                          {"when": "one", "unit": 98811, "voice": "not-recorded"}]}
            lines = build.story_pictures(s, out)
            self.assertEqual(lines, [{"when": "enter", "unit": 98810, "file": "blue-argalia-greet.ogg"}])
            self.assertTrue(os.path.isfile(os.path.join(out, "story", "blue-argalia-greet.ogg")))
            with self.assertRaises(ValueError):
                build.story_pictures({"key": "blue", "story": [{"when": "enter", "voice": "argalia-greet"}]}, out)   # whose?
            with open(os.path.join(out, "manifest.json"), "w") as f:
                json.dump({"format": build.FORMAT, "kind": "fight", "skins": ["blue"], "files": [], "story": lines}, f)
            got = client.fight_stories(tmp, {"blue"})
            self.assertEqual([(w, u, n) for w, u, n, _, _ in got], [("enter", 98810, "blue-argalia-greet.ogg")])


class Phases(unittest.TestCase):
    """A boss changes form in place: its later forms leave the waves, it keeps 1 HP, its forms'
    story lines become its own with the form's number, and the client patch gets each form."""

    def fight(self):
        return {"key": "nt", "kind": "fight", "phases": {"98805": [{"to": 98806, "at": 1}]},
                "records": {"enemy": {"98805": {"=clone": 1, "+passives": [5]}, "98806": {"=clone": 2, "+passives": [7]}},
                            "battle-exp-dungeon": {"1": {"waveList": [{"unitList": [{"unitID": 98805}, {"unitID": 50}]},
                                                                       {"unitList": [{"unitID": 98806}, {"unitID": 50}]},
                                                                       {"unitList": [{"unitID": 60}]}]}}},
                "story": [{"when": "one", "unit": 98805, "scene": "A"}, {"when": "half", "unit": 98806, "scene": "B"},
                          {"when": "enter", "unit": 98806, "scene": "C"}]}

    def test_the_forms_leave_the_waves_and_the_story_follows_the_boss(self):
        from limbus_skins import build
        s = build.with_phases({"nt": self.fight()})["nt"]
        waves = s["records"]["battle-exp-dungeon"]["1"]["waveList"]
        self.assertEqual([[u["unitID"] for u in w["unitList"]] for w in waves], [[98805, 50], [60]])
        self.assertEqual(s["records"]["enemy"]["98805"]["+passives"], [5, build.COLD_BODY])
        self.assertEqual(s["story"], [{"when": "one", "unit": 98805, "scene": "A"},
                                      {"when": "half", "unit": 98805, "scene": "B", "phase": 1}])
        self.assertNotIn("_phase_chain", build.with_phases({"x": {"kind": "fight"}})["x"])
        with self.assertRaises(ValueError):
            build.with_phases({"nt": dict(self.fight(), phases={"98805": [{"at": 1}]})})

    def test_each_form_takes_the_place_of_the_one_before(self):
        from limbus_skins import build
        s = build.with_phases({"nt": self.fight()})["nt"]
        edits = {98805: {"attributeList": [{"skillId": 11}, {"skillId": 12}]},
                 98806: {"attributeList": [{"skillId": 21}, {"skillId": 12}, {"skillId": 23}], "+passives": [7, build.COLD_BODY]}}
        got = build.phase_lines(s, edits, lambda i: {"appearance": f"{i}_Body"})
        self.assertEqual(got, [{"unit": 98805, "at": 1, "body": "98806_Body", "skills": [[11, 21]], "passives": [7]}])

    def test_the_client_patch_reads_them(self):
        from limbus_skins import build, client
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "built", "nt")
            os.makedirs(out)
            with open(os.path.join(out, "manifest.json"), "w") as f:
                json.dump({"format": build.FORMAT, "kind": "fight", "skins": ["nt"], "files": [],
                           "story": [{"when": "half", "unit": 98805, "phase": 1, "file": "@B"}],
                           "phases": [{"unit": 98805, "at": 1, "body": "98806_Body", "skills": [[11, 21]], "passives": [7]},
                                      {"unit": 98805, "at": 1, "body": "bad name"}]}, f)
            self.assertEqual(client.fight_phases(tmp, {"nt"}), ["98805\t1\t98806_Body\t11:21\t7\n"])
            self.assertEqual([t for *_, t in client.fight_stories(tmp, {"nt"})], ["nt\t1"])


class StandingPages(unittest.TestCase):
    """Story standings are laid out as the game's own pages: drawn 2048 tall whatever their pixels,
    so the whole figure must take 70% of the page from its head, feet on the page's foot."""

    def test_a_figure_is_seventy_percent_of_its_page_feet_down(self):
        from PIL import Image
        fig = Image.new("RGBA", (100, 500), (0, 0, 0, 0))
        fig.paste((200, 0, 0, 255), (10, 60, 90, 500))      # body, head top at row 60
        fig.paste((200, 0, 0, 255), (48, 0, 52, 60))        # a spear over the head
        from limbus_skins import build
        page = build.standing_page(fig)
        box = page.getbbox()
        self.assertAlmostEqual((box[3] - (box[1] + 60)) / page.height, build.STAND_FIGURE, delta=0.01)
        self.assertLessEqual(page.height - box[3], 3)
        self.assertEqual(build.standing_head({}), [0.0, 289])
        self.assertEqual(build.standing_head({"head": [5, 300]}), [5.0, 300.0])


class BackgroundsFromAFolder(unittest.TestCase):
    """A background group with "dir" reads its pictures from there (the Black Forest's birds, shipped
    in data/art/twilight) and names them <group>_<stem>.pic; a dir that isn't a plain path is refused."""

    def test_dir_pictures_and_names(self):
        import tempfile
        from PIL import Image
        from limbus_skins import build
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "art", "birds"))
            Image.new("RGB", (16, 9), (1, 2, 3)).save(os.path.join(d, "art", "birds", "big.png"))
            lines, missing = build.build_backgrounds({"tw": {"scenes": ["TW_"], "dir": "art/birds", "map": {"tw_big": "big.png"}}},
                                                     d, os.path.join(d, "out"))
            self.assertEqual((lines, missing), ([("TW_", "tw_big", "tw_big.pic")], []))
            self.assertTrue(os.path.isfile(os.path.join(d, "out", "tw_big.pic")))
            with self.assertRaises(ValueError):
                build.build_backgrounds({"tw": {"dir": "../x", "map": {}}}, d, os.path.join(d, "out"))


class IdleImages(unittest.TestCase):
    def test_a_rig_that_draws_nothing_falls_back_to_the_idle_sprite(self):
        """Alyssa's rig has its texture in another bundle: an empty picture, and no pfp or card."""
        from unittest import mock
        from PIL import Image
        from limbus_skins import repaint, spine
        rig = {"atlas": 0, "skeleton": 0, "textures": {}, "skin": None}
        with mock.patch.object(repaint, "unitypy"), mock.patch.object(repaint, "bundle_assets", return_value={"A": (1, {1})}), \
                mock.patch.object(spine, "body_spines", return_value=[rig]), mock.patch.object(spine, "text_of", return_value="{}"), \
                mock.patch.object(spine, "parse_atlas", return_value=[{"name": "a.png"}]), \
                mock.patch.object(spine, "render", return_value=(Image.new("RGBA", (9, 9)), None)), \
                mock.patch.object(repaint, "clip_frames", return_value={"A_Default": (["sprite"], 1)}), \
                mock.patch.object(repaint, "render", return_value=(Image.new("RGBA", (20, 40), "red"), None)):
            self.assertEqual(repaint.idle_image("x", "A", 80).size, (40, 80))


class SongsOfTheirOwn(unittest.TestCase):
    """A Purgatorio stage can play its own song (Canto IV: Gone Angels only on the Black Silence's
    stage); no song gets a card on screen (friend, 12-16: "remove that lil icon")."""

    def test_stage_music_and_no_cards(self):
        import tempfile
        from limbus_skins import build, client
        spec = {"cantos": [{"subchapter": 204, "stages": [
            {"fight": "blue", "node": 20401, "music": {"file": "a.ogg", "title": "A", "by": "x"}},
            {"fight": "blue", "node": 20402}]}]}
        self.assertEqual(build.stage_music(spec, {"blue": {}}), {"20401": {"file": "a.ogg", "title": "A", "by": "x"}})
        self.assertEqual(build.stage_music(spec, {}), {})
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "music"))
            for n in ("a.ogg", "f.ogg"):
                open(os.path.join(d, "music", n), "wb").close()
            for k, m in (("blue", {"kind": "fight", "skins": ["blue"], "music": {"request": "EnterExpDungeon", "dungeon": 15, "file": "f.ogg", "title": "F"}}),
                         ("pg", {"kind": "stages", "skins": ["pg"], "stages": {"blue": [20401, 20402]},
                                 "music": build.stage_music(spec, {"blue": {}})})):
                os.makedirs(os.path.join(d, "built", k))
                with open(os.path.join(d, "built", k, "manifest.json"), "w") as f:
                    json.dump(m, f)
            got = {(r, n, f) for r, n, f, _, _ in client.fight_music(d, {"blue", "pg"})}
            self.assertEqual(got, {("EnterExpDungeon", 15, "f.ogg"), ("EnterStageBattle", 20401, "a.ogg"), ("EnterStageBattle", 20402, "f.ogg")})
            self.assertFalse(hasattr(client, "song_names"))
            os.remove(os.path.join(d, "music", "a.ogg"))             # its own song isn't here: the game's, not the fight's
            self.assertEqual({(r, n) for r, n, *_ in client.fight_music(d, {"blue", "pg"})},
                             {("EnterExpDungeon", 15), ("EnterStageBattle", 20402)})

    def test_purgatorios_songs_and_canto_ix_in_ruinas_order(self):
        from limbus_skins import build
        with open(os.path.join(os.path.dirname(build.__file__), "data", "skins.json"), encoding="utf-8") as f:
            spec = json.load(f)["rules"]["purgatorio"]["purgatorio"]
        stages = {s["node"]: s for c in spec["cantos"] for s in c["stages"]}
        ix = [stages[n] for n in (20401, 20402, 20403)]
        self.assertEqual([(s["title"], s["enter"], s["exit"], s["waves"]) for s in ix],
                         [("The Blue Reverberation", "PG204A", "PG204B", [0]), ("The Black Silence", "PG204C", "PG204D", [1]),
                          ("The Distorted Reverberation", "PG204E", "PG204F", [2])])
        self.assertTrue(all("music" in s for s in ix))               # Roland's never fall back to the two covers
        self.assertEqual({n for n, s in stages.items() if s.get("music", {}).get("file") == "shanghaivania.ogg"},
                         {20201, 20601, 20801, 21001})


class ShippedStories(unittest.TestCase):
    def test_a_fresh_install_finds_the_stories_pictures_and_voices_limbus_skins_ships(self):
        from importlib import resources
        from limbus_skins import build, client
        shipped = resources.files("limbus_skins").joinpath("data", "backgrounds")
        with tempfile.TemporaryDirectory() as tmp:            # a player's data dir: nothing of ours in it
            got = build.story_asset(tmp, "backgrounds", "src", "ch7_Black_1.png")
            if shipped.is_dir():                              # a release checkout (git never holds them)
                self.assertTrue(os.path.isfile(got) and not got.startswith(tmp))
                self.assertIn("story_PG204C_poem.ogg", client.story_voices(tmp))   # Roland's poem, in the story
            else:
                self.assertEqual(got, os.path.join(tmp, "backgrounds", "src", "ch7_Black_1.png"))
            os.makedirs(os.path.join(tmp, "backgrounds", "src"))
            open(os.path.join(tmp, "backgrounds", "src", "ch7_Black_1.png"), "wb").close()
            self.assertTrue(build.story_asset(tmp, "backgrounds", "src", "ch7_Black_1.png").startswith(tmp))   # this machine's wins


class Stickman(unittest.TestCase):
    def _figure(self):
        """A 60x100 figure: a 30x30 head on a 40-wide body block with two 10-wide legs."""
        from PIL import Image, ImageDraw
        img = Image.new("RGBA", (80, 120), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.rectangle([25, 10, 54, 39], fill=(200, 160, 120, 255))      # head
        d.rectangle([20, 40, 59, 79], fill=(40, 60, 200, 255))        # torso
        d.rectangle([22, 80, 31, 109], fill=(40, 40, 40, 255))        # legs
        d.rectangle([48, 80, 57, 109], fill=(40, 40, 40, 255))
        return img

    def test_the_head_stays_and_the_body_becomes_thin_lines(self):
        from limbus_skins import stick
        img = self._figure()
        out = stick.stickify(img, head_px=30, width_px=4)
        self.assertEqual(out.size, img.size)
        self.assertEqual(out.getpixel((40, 25)), img.getpixel((40, 25)))   # the head, untouched
        a = out.getchannel("A")
        torso_row = [x for x in range(80) if a.getpixel((x, 60)) > 0]
        self.assertTrue(torso_row and len(torso_row) <= 10)                  # a 40-wide torso is a stick now
        self.assertEqual(a.getpixel((21, 60)), 0)                            # its old edge is gone
        self.assertTrue(any(a.getpixel((x, 100)) for x in range(18, 36)))    # the left leg is still there...
        self.assertTrue(any(a.getpixel((x, 100)) for x in range(44, 62)))    # ...and the right
        self.assertTrue(len([x for x in range(80) if a.getpixel((x, 100))]) <= 16)

    def test_slim_keeps_the_head_and_squeezes_the_body_to_a_hair_in_one_colour(self):
        from limbus_skins import stick
        img = self._figure()
        out = stick.stickify(img, head_px=30, width_px=2, slim=0.06, pivot_x=40, keep_head=True, fill=(70, 150, 60))
        self.assertEqual(out.getpixel((40, 25)), img.getpixel((40, 25)))   # his own head, where it was
        a = out.getchannel("A")
        row = [x for x in range(80) if a.getpixel((x, 60)) > 0]
        self.assertTrue(row and len(row) <= 4 and min(row) >= 37 and max(row) <= 43)   # a hair, on the pivot
        r, g, b, _ = out.getpixel((row[0], 60))
        self.assertTrue(g > r and g > b)                                     # green, whatever he wore
        gone = stick.stickify(img, head_px=30, width_px=2, slim=0.5, pivot_x=40)
        self.assertEqual(gone.getchannel("A").getpixel((40, 25)), 0)         # without keep_head: no head

    def test_a_bat_held_over_the_head_isnt_taken_for_it(self):
        from PIL import ImageDraw
        from limbus_skins import stick
        img = self._figure()
        ImageDraw.Draw(img).line([(40, 0), (75, 0), (75, 14)], fill=(0, 0, 0, 255), width=3)   # thin, above the head
        out = stick.stickify(img, head_px=30, width_px=4, skip_px=8)
        self.assertEqual(out.getpixel((40, 25)), img.getpixel((40, 25)))   # the head is still drawn
        self.assertEqual(out.getpixel((40, 35)), img.getpixel((40, 35)))   # down to its own chin

    def test_a_wobbly_limb_is_drawn_straight(self):
        from limbus_skins import stick
        wobble = [(x, 10 + (x % 2)) for x in range(30)]                      # a line that jitters by a pixel
        self.assertEqual(stick.straighten(wobble), [(0, 10), (29, 11)])
        bent = [(x, 0) for x in range(10)] + [(9, y) for y in range(1, 10)]   # an elbow stays an elbow
        self.assertEqual(stick.straighten(bent), [(0, 0), (9, 0), (9, 9)])

    def test_spurs_and_lone_streaks_are_dropped(self):
        from limbus_skins import stick
        g = [[0] * 40 for _ in range(12)]
        for x in range(2, 38):
            g[5][x] = 1                                                      # a long limb
        g[4][20] = g[3][20] = 1                                              # a 2-pixel spur off it
        g[10][2] = g[10][3] = g[10][4] = 1                                   # a short streak on its own
        cells = {p for path in stick.limbs(g, 6) for p in path}
        self.assertTrue({(x, 5) for x in range(2, 38)} <= cells)
        self.assertFalse({(20, 3), (2, 10), (3, 10), (4, 10)} & cells)

    def test_an_arm_that_touches_the_head_becomes_a_stick(self):
        from PIL import ImageDraw
        from limbus_skins import stick
        img = self._figure()
        ImageDraw.Draw(img).rectangle([55, 20, 78, 22], fill=(250, 0, 250, 255))   # thin, off the head's side
        out = stick.stickify(img, head_px=30, width_px=2)
        self.assertEqual(out.getpixel((40, 25)), img.getpixel((40, 25)))   # the head is kept
        self.assertNotEqual(out.getpixel((74, 21))[:3], (250, 0, 250))      # the arm isn't, as drawn

    def test_an_empty_picture_comes_back_as_it_was(self):
        from PIL import Image
        from limbus_skins import stick
        img = Image.new("RGBA", (10, 10), (0, 0, 0, 0))
        self.assertEqual(stick.stickify(img, 5, 2).tobytes(), img.tobytes())

    def test_thinning_keeps_a_line_one_pixel_wide(self):
        from limbus_skins import stick
        grid = [[1 if 2 <= x <= 6 and 1 <= y <= 18 else 0 for x in range(9)] for y in range(20)]
        thin = stick.thin(grid)
        rows = [sum(r) for r in thin]
        self.assertTrue(all(c <= 2 for c in rows))
        self.assertGreater(sum(rows), 8)                                     # still a long line


class LorText(unittest.TestCase):
    TABLES = [
        ("CardInfo_test", b"""<?xml version="1.0" encoding="utf-8"?><DiceCardXmlRoot>
          <Card ID="1"><Name>x</Name><Rarity>Rare</Rarity><Spec Range="Near" Cost="2" /><Script>pageScript</Script>
            <BehaviourList><Behaviour Min="5" Dice="9" Type="Atk" Detail="Slash" Script="dieScript" />
              <Behaviour Min="5" Dice="8" Type="Atk" Detail="Hit" Script="dieScript" /></BehaviourList></Card>
          <Card ID="2"><Rarity>Unique</Rarity><Spec Range="FarArea" Cost="6" /><Script></Script>
            <BehaviourList><Behaviour Min="28" Dice="42" Type="Atk" Detail="Penetrate" Script="other" /></BehaviourList></Card>
          <Card ID="3"><Rarity>Rare</Rarity><Spec Range="Near" Cost="1" />
            <BehaviourList><Behaviour Min="4" Dice="8" Type="Standby" Detail="Slash" /></BehaviourList></Card>
          </DiceCardXmlRoot>"""),
        ("EN_BattleCards", b"""<r><cardDescList><BattleCardDesc ID="1"><LocalizedName>Page One</LocalizedName><Ability /></BattleCardDesc>
          <BattleCardDesc ID="2"><LocalizedName>Page Two</LocalizedName></BattleCardDesc></cardDescList></r>"""),
        ("EN_BattleCardAbilities", b"""<r><BattleCardAbility ID="pageScript"><Desc>page ability</Desc></BattleCardAbility>
          <BattleCardAbility ID="dieScript"><Desc>die ability</Desc></BattleCardAbility>
          <BattleCardAbility ID="other"><Desc>other die ability</Desc></BattleCardAbility></r>"""),
        ("EN_PassiveDesc", b"""<r><PassiveDesc ID="9"><Name>Retort</Name><Desc>passive text</Desc></PassiveDesc></r>"""),
        ("EN_PassiveDesc", b"<r><broken"),
    ]

    def test_a_page_in_ruinas_own_words(self):
        from limbus_skins import lortext
        book = lortext.Book(self.TABLES)
        self.assertEqual(book.page(1), {"name": "Page One", "flavor": "Combat Page · Rare · Cost 2 · Slash 5-9, Blunt 5-8\n"
                                        "page ability\ndie ability"})
        self.assertEqual(book.page("2")["flavor"], "Combat Page · Unique · Cost 6 · Mass (Summation) · Pierce 28-42\n"
                                                   "other die ability")
        with self.assertRaises(lortext.LorTextError):
            book.page(3)                                    # a page with no English name
        self.assertEqual(book.passive(9), {"name": "Retort", "flavor": "Passive · passive text"})

    def test_texts_take_ruinas_words_and_keep_their_own(self):
        from limbus_skins import lortext
        book = lortext.Book(self.TABLES)
        out = lortext.resolve({"1": {"lor_card": 1}, "2": {"lor_card": 2, "name": "Mine"},
                               "defense": {"lor_passive": 9}, "3": {"name": "Plain"}}, book)
        self.assertEqual(out["1"]["name"], "Page One")
        self.assertEqual(out["2"]["name"], "Mine")
        self.assertTrue(out["2"]["flavor"].startswith("Combat Page · Unique"))
        self.assertEqual(out["defense"]["name"], "Retort")
        self.assertEqual(out["3"], {"name": "Plain"})

    def test_a_pages_dice(self):
        from limbus_skins import lortext
        book = lortext.Book(self.TABLES)
        self.assertEqual(book.dice(1), [(5, 9, "Atk", "Slash"), (5, 8, "Atk", "Hit")])
        self.assertEqual(book.dice(3, "Atk"), [])                      # a counter die isn't an attack
        with self.assertRaises(lortext.LorTextError):
            book.dice(77)

    def test_a_kit_is_built_with_ruinas_dice(self):
        from limbus_skins import build, lortext
        skins = {"k": {"key": "k", "kind": "kit", "identity": 10101, "moves": {"1": {"lor_dice": 1, "coins": [0, 0]}}}}
        pers = {10101: {"id": 10101, "attributeList": [{"skillId": 1, "number": 3}], "defenseSkillIDList": [2]}}
        with tempfile.TemporaryDirectory() as data, FakeGame(skins, pers) as g, \
                mock.patch.object(lortext, "shipped_book", return_value=None), \
                mock.patch.object(lortext, "read_tables", return_value=self.TABLES):   # nothing shipped: the install
            res = build.build(["k"], "game", "cache", data, log=lambda *a: None)
        self.assertTrue(res["k"][0], res)
        shell = g.written["skills"][1]["skillData"][0]
        self.assertEqual((shell["defaultValue"], [c["scale"] for c in shell["coinList"]], shell["atkType"]), (5, [2, 2], "SLASH"))
        with tempfile.TemporaryDirectory() as data, FakeGame(skins, pers), \
                mock.patch.object(lortext, "read_tables", side_effect=lortext.LorTextError("not installed")):
            res = build.build(["k"], "game", "cache", data, log=lambda *a: None)
        self.assertEqual(res["k"][0], False)                         # no Ruina: the kit isn't guessed
        self.assertIn("Library of Ruina", res["k"][1])

    def test_moves_take_ruinas_dice(self):
        # each hit as hard as Ruina's die: all tails its lowest, all heads its highest; the coin
        # count stays the one written (the animation's), its sin and effects stay the skin's own
        from limbus_skins import lortext
        tables = self.TABLES + [("CardInfo_def", b"""<r><Card ID="4"><Spec Cost="1" /><BehaviourList>
            <Behaviour Min="5" Dice="9" Type="Def" Detail="Guard" /><Behaviour Min="4" Dice="8" Type="Atk" Detail="Hit" />
            </BehaviourList></Card></r>""")]
        book = lortext.Book(tables)
        moves = {"1": {"lor_dice": 1, "coins": [20, 20], "attributeType": "CRIMSON", "onHit": {"buffKeyword": "X"}},
                 "4": {"lor_dice": 2, "coins": [15] * 9},
                 "defense": {"lor_dice": 4, "coins": [10]},
                 "2": {"atkType": "HIT", "defaultValue": 7, "coins": [3]}}
        out = lortext.resolve_moves(moves, book)
        self.assertEqual(out["1"], {"defaultValue": 5, "coins": [2, 2], "atkType": "SLASH", "attributeType": "CRIMSON",
                                    "onHit": {"buffKeyword": "X"}})
        self.assertEqual((out["4"]["defaultValue"], out["4"]["coins"], out["4"]["atkType"]),
                         (28, [1, 1, 1, 1, 2, 2, 2, 2, 2], "PENETRATE"))
        self.assertEqual((out["defense"]["defaultValue"], out["defense"]["coins"]), (5, [4]))   # its block die
        self.assertNotIn("atkType", out["defense"])
        self.assertEqual(out["2"], moves["2"])                        # written out: as it is
        self.assertTrue(lortext.uses_dice(moves))
        with self.assertRaises(lortext.LorTextError):
            lortext.resolve_moves(moves, None)                       # no Ruina installed: no guessing
        self.assertNotIn("lor_card", out["1"])
        self.assertTrue(lortext.uses_lor({"1": {"lor_card": 1}}))
        self.assertFalse(lortext.uses_lor({"1": {"name": "x"}}))


class Auras(unittest.TestCase):
    def _frames(self):
        """An idle frame and a skill frame of a 100px-tall body standing on its pivot."""
        from PIL import Image
        from limbus_skins import lor
        src, rendered = {}, {}
        for kind in ("idle", "S1"):
            f = lor.Frame(kind, Image.new("RGBA", (20, 100), (0, 0, 255, 255)), (0.5, 0.0), 100)
            src[kind] = [f]
            rendered[f.path_id] = (f.read().image, f.read(), (0.5, 0.0))
        return src, rendered

    def _bake(self, specs, sprites, src, rendered):
        from limbus_skins import repaint
        notes = []
        with mock.patch("limbus_skins.aura.textures", side_effect=lambda spec, locate: sprites[spec["style"]]):
            done = repaint._bake_aura(specs, None, src, rendered, notes)
        return done, notes

    STRIKE = {"style": "strike", "kinds": ["S1", "S2", "S3"], "size": 0.3}
    MIST = {"style": "mist", "count": 2, "size": 0.2}

    def test_strike_only_on_skill_frames(self):
        from PIL import Image
        src, rendered = self._frames()
        idle_before = rendered[src["idle"][0].path_id][0].tobytes()
        arc = Image.new("RGBA", (30, 10), (255, 0, 0, 255))
        done, _ = self._bake([self.STRIKE], {"strike": [arc]}, src, rendered)
        self.assertEqual(rendered[src["idle"][0].path_id][0].tobytes(), idle_before)
        self.assertNotEqual(rendered[src["S1"][0].path_id][0].size, (20, 100))
        self.assertEqual([d[0]["style"] for d in done], ["strike"])

    def test_strike_in_front_on_the_facing_side(self):
        from PIL import Image
        src, rendered = self._frames()
        arc = Image.new("RGBA", (30, 10), (255, 0, 0, 255))
        self._bake([self.STRIKE], {"strike": [arc]}, src, rendered)
        img, _, (px, py) = rendered[src["S1"][0].path_id]
        fx = px * img.width
        reds = [x for x in range(img.width) for y in range(img.height) if img.getpixel((x, y))[:3] == (255, 0, 0)]
        self.assertTrue(reds and min(reds) > fx - 10 and sum(reds) / len(reds) > fx)   # ahead of her, to the right

    def test_auras_compose_mist_then_strike(self):
        from PIL import Image
        from limbus_skins import aura
        src, rendered = self._frames()
        sprites = {"mist": [Image.new("RGBA", (40, 40), (90, 0, 0, 200))], "strike": [Image.new("RGBA", (30, 10), (255, 0, 0, 255))]}
        i = src["S1"][0].path_id
        img, sd, pv = rendered[i]
        a, pa = aura.bake(img, pv, sprites["mist"], self.MIST, 100, 1)          # S1 is the second frame: seed 1
        want, _ = aura.bake(a, pa, sprites["strike"], self.STRIKE, 100, 0)       # first frame the strike draws on
        self._bake([self.MIST, self.STRIKE], sprites, src, rendered)
        self.assertEqual(rendered[i][0].tobytes(), want.tobytes())

    def test_an_idle_rig_can_carry_a_thicker_swarm(self):
        from limbus_skins import aura
        spec = {"style": "swarm", "count": 8, "size": 0.14, "idle": {"count": 18, "size": 0.2}}
        idle = aura.idle_spec(spec)
        self.assertEqual((idle["count"], idle["size"], idle["style"]), (18, 0.2, "swarm"))
        self.assertEqual(len(aura._placements(idle, 2, 100.0, 0)), 18)
        self.assertEqual(len(aura._placements(spec, 2, 100.0, 0)), 8)          # the drawn frames keep theirs
        self.assertEqual(aura.idle_spec({"count": 3}), {"count": 3})

    def test_missing_donor_is_a_note(self):
        from limbus_skins import aura, repaint
        src, rendered = self._frames()
        before = {k: v[0].tobytes() for k, v in rendered.items()}
        notes = []
        with mock.patch("limbus_skins.aura.textures", side_effect=aura.AuraError("1079_Sancho has no Fx_X")):
            done = repaint._bake_aura([self.STRIKE], None, src, rendered, notes)
        self.assertEqual(done, [])
        self.assertTrue(any("no aura" in n and "Fx_X" in n for n in notes))
        self.assertEqual({k: v[0].tobytes() for k, v in rendered.items()}, before)

    def test_tint_makes_the_grey_background_clear(self):
        from PIL import Image
        from limbus_skins import aura
        img = Image.new("RGBA", (8, 8), (80, 80, 80, 255))
        img.putpixel((4, 4), (230, 230, 230, 255))
        out = aura.tint(img, (150, 0, 0))
        self.assertEqual(out.getpixel((0, 0))[3], 0)
        self.assertEqual(out.getpixel((4, 4)), (150, 0, 0, 255))

    def test_bake_keeps_the_feet_on_the_pivot(self):
        from PIL import Image
        from limbus_skins import aura
        body = Image.new("RGBA", (20, 100), (0, 0, 255, 255))
        fly = Image.new("RGBA", (10, 10), (255, 0, 0, 255))
        spec = {"style": "swarm", "count": 6, "size": 0.2}
        out, (px, py) = aura.bake(body, (0.5, 0.0), [fly], spec, 100, seed=3)
        self.assertGreater(out.width, body.width)                    # flies outside the body grow the canvas
        fx, fy = round(px * out.width), round((1 - py) * out.height)
        self.assertEqual(out.getpixel((fx, fy - 1)), (0, 0, 255, 255))   # just above the feet: still the body
        again, _ = aura.bake(body, (0.5, 0.0), [fly], spec, 100, seed=3)
        self.assertEqual(out.tobytes(), again.tobytes())             # the same frame bakes the same way


class Tints(unittest.TestCase):
    def test_a_palette_maps_dark_middle_and_light(self):
        from PIL import Image
        from limbus_skins import tint
        img = Image.new("RGBA", (3, 1))
        for x, px in enumerate([(0, 0, 0, 255), (127, 127, 127, 255), (255, 255, 255, 90)]):
            img.putpixel((x, 0), px)
        out = tint.colorize(img, {"palette": [[5, 14, 5], [14, 112, 16], [70, 225, 55]]})
        self.assertEqual([out.getpixel((x, 0)) for x in range(3)], [(5, 14, 5, 255), (14, 112, 16, 255), (70, 225, 55, 90)])

    def test_colorize_goes_green_and_keeps_alpha_and_light(self):
        from PIL import Image
        from limbus_skins import tint
        img = Image.new("RGBA", (3, 1))
        img.putdata([(20, 20, 20, 255), (200, 40, 40, 128), (240, 240, 240, 0)])
        res = tint.colorize(img, {"hue": 120})
        out = [res.getpixel((x, 0)) for x in range(3)]
        self.assertEqual([p[3] for p in out], [255, 128, 0])
        dark, red = out[0], out[1]
        self.assertTrue(red[1] > red[0] and red[1] > red[2])        # green dominates
        lum = lambda p: 0.299 * p[0] + 0.587 * p[1] + 0.114 * p[2]  # noqa: E731
        self.assertLess(lum(dark), lum(red))                        # light order kept

    def test_premultiplied_pages_stay_premultiplied(self):
        from PIL import Image
        from limbus_skins import tint
        img = Image.new("RGBA", (1, 1), (100, 0, 0, 100))          # premultiplied: rgb <= a
        p = tint.colorize(img, {"hue": 120}, pma=True).getpixel((0, 0))
        self.assertEqual(p[3], 100)
        self.assertTrue(all(c <= 100 for c in p[:3]))

    def test_a_shift_names_both_bodies_for_the_client_patch(self):
        from limbus_skins.build import shift_rule
        ids = {10701: {"appearance": "10701_Heathclif_BaseAppearance"}, 10710: {"appearance": "10710_Heathclif_WHuntAppearance"}}
        skin = {"identity": 10701, "shift": {"to": 10710, "hp": 50}}
        self.assertEqual(shift_rule(skin, ids), {"from": "10701_",          # every body of his (a Canto VI one too)
                                                 "to": "10710_Heathclif_WHuntAppearance", "hp": 50})
        self.assertIsNone(shift_rule({"identity": 10701}, ids))
        rec = {"attributeList": [{"skillId": 1070101}, {"skillId": 1070102}, {"skillId": 1070103}]}
        both = shift_rule({"identity": 10701, "shift": {"to": 10710, "hp": 50, "skill": "3"}}, ids, rec)
        self.assertEqual((both["hp"], both["skill"]), (50, 1070103))
        only = shift_rule({"identity": 10701, "shift": {"to": 10710, "skill": "1"}}, ids, rec)
        self.assertEqual((only.get("hp"), only["skill"]), (None, 1070101))
        with self.assertRaises(ValueError):
            shift_rule({"identity": 10701, "shift": {"to": 10710, "skill": "9"}}, ids, rec)
        with self.assertRaises(ValueError):
            shift_rule({"identity": 10701, "shift": {"to": 10710}}, ids, rec)       # neither hp nor skill
        for bad in ({"to": 99999, "hp": 50}, {"to": 10710, "hp": 0}, {"to": 10710, "hp": "50"}):
            with self.assertRaises(ValueError):
                shift_rule({"identity": 10701, "shift": bad}, ids)


class Smoothing(unittest.TestCase):
    """Eased clips (ease.py) and kits held to the game's range (helpers.level_kits)."""

    def test_the_curves_pass_through_their_keys_and_never_overshoot(self):
        from limbus_skins import ease
        keys = [(0.0, 0.0), (0.1, -0.2), (0.2, 0.9), (0.6, 0.9), (1.0, 0.0)]
        spans = ease.cubics(keys)
        self.assertEqual([(t, c[3]) for t, c in spans], keys)
        for (t, c), (u, _) in zip(spans, spans[1:]):
            lo, hi = sorted((c[3], dict(keys)[u]))
            for i in range(21):
                x = (u - t) * i / 20
                self.assertTrue(lo - 1e-9 <= ((c[0] * x + c[1]) * x + c[2]) * x + c[3] <= hi + 1e-9, (t, x))
        for kind in ("idle", "move", "gud", "miss", "dmg", "dead", "S1", "S4"):
            keys = ease.movement(kind, [(0.0, "A"), (0.2, "A|smear"), (0.3, "A")], 1.0)
            self.assertTrue(keys, kind)
            times = [t for t, _ in keys]
            self.assertEqual(times, sorted(set(times)), kind)
            self.assertTrue(0 <= times[0] and times[-1] <= 1.0 + 1e-6, (kind, times))
            for _, (lean, sx, sy, step) in keys:            # a lean, a stretch: the figure stays a figure
                self.assertTrue(abs(lean) < 30 and 0.7 < sx < 1.35 and 0.7 < sy < 1.35 and abs(step) < 1, (kind, keys))
        for kind in ("idle", "move"):                       # a loop ends as it starts
            keys = ease.movement(kind, [(0.0, "A")], 1.0)
            self.assertEqual(keys[0][1], keys[-1][1], kind)
        self.assertIsNone(ease.movement("Appear", [(0.0, "A")], 1.0))

    def test_a_character_drawn_frame_by_frame_is_left_to_its_drawings(self):
        from limbus_skins import ease
        self.assertTrue(ease.drawn_through([f"atk{i}" for i in range(9)]))
        self.assertFalse(ease.drawn_through(["Slash", "Hit", "Penetrate", "Guard", "S1"]))
        self.assertFalse(ease.drawn_through(["a1", "a2"]))

    def test_beats_land_where_the_old_frames_did(self):
        from PIL import Image
        from limbus_skins import motion
        img = Image.new("RGBA", (40, 80), (200, 30, 30, 255))
        poses = [(n, img, (0.5, 0.0), 1.0) for n in ("Slash", "Penetrate")]
        for boss in (False, True):
            self.assertEqual(len(motion.beats("S1", poses, boss)), len(motion.animate("S1", poses, boss=boss)))
        self.assertEqual({n for n, *_ in motion.beats("S1", poses)}, {"Slash", "Slash|smear", "Penetrate", "Penetrate|smear"})

    def lists(self, *skills):
        return {"skill": [{"id": i, "skillData": [{"defaultValue": b, "coinList": [{"scale": c, "operatorType": "ADD"}] * n}]}
                          for i, b, c, n in skills]}

    def test_a_skill_out_of_range_becomes_the_identitys_own_copy(self):
        from limbus_skins import helpers
        ls = self.lists((101, 20, 10, 2), (102, 5, 5, 2), (103, 6, 4, 4), (104, 30, 20, 1), (105, 40, 0, 0), (106, 90, 5, 1))
        ls["personality"] = [{"id": 10799, "defenseSkillIDList": [104], "attributeList": str(
            [{"skillId": 101, "number": 3}, {"skillId": 102, "number": 2}, {"skillId": 103, "number": 1},
             {"skillId": 105, "number": 1}, {"skillId": 106, "number": 0}])},
            {"id": 10701, "defenseSkillIDList": [], "attributeList": [{"skillId": 101, "number": 3}]}]
        ls["skin"] = [{"skinId": 10799, "skillDataList": [{"skillId": 101}, {"skillId": 104}]}]
        was = copy.deepcopy(ls["skill"])
        made, came = helpers.level_kits(ls, {10799}, set())
        self.assertEqual(came, {1079960: 101, 1079961: 104})
        self.assertEqual([helpers.top_power(m) for m in made], [18, 22])
        self.assertEqual([len(m["skillData"][0]["coinList"]) for m in made], [2, 1])     # nothing added, nothing taken
        self.assertEqual(ls["skill"], was)                  # the game's own records: other units fight with them
        me, other = ls["personality"]
        self.assertIsInstance(me["attributeList"], str)
        self.assertEqual([a["skillId"] for a in helpers.lit(me["attributeList"])], [1079960, 102, 103, 105, 106])
        self.assertEqual((me["defenseSkillIDList"], other["attributeList"][0]["skillId"]), ([1079961], 101))
        self.assertEqual([d["skillId"] for d in ls["skin"][0]["skillDataList"]], [101, 104, 1079960, 1079961])

    def test_a_weak_skill_of_its_own_is_raised_where_it_stands(self):
        from limbus_skins import helpers
        ls = self.lists((1079901, 2, 1, 1), (1079902, 30, 1, 1))
        ls["personality"] = [{"id": 10799, "defenseSkillIDList": [],
                              "attributeList": [{"skillId": 1079901, "number": 3}, {"skillId": 1079902, "number": 2}]}]
        made, came = helpers.level_kits(ls, {10799}, {1079901, 1079902})
        self.assertEqual((made, came, [helpers.top_power(r) for r in ls["skill"]]), ([], {1079901: 1079901}, [8, 31]))


if __name__ == "__main__":
    unittest.main()


class AllTheirFrames(unittest.TestCase):
    """frames.py: a drawn character plays every frame it is drawn in, not as many as its donor body
    has (friend, 12-13: "apocalypse bird lacks his lob animations and so does every other
    character from library or lob")."""

    def test_a_frame_track_is_written_as_unity_writes_it(self):
        from limbus_skins import frames
        still = [4286578687, 1, 0, 0, 0, 0, 0, 2139095040, 0]       # Heathcliff's guard, as the game ships it
        self.assertEqual(frames.encode(0, [0.0]), still)
        back = frames.decode(frames.encode(2, [0.0, 0.25, 0.5]))
        self.assertEqual([round(t, 3) for t, _ in back[1:-1]], [0.25, 0.5])
        self.assertEqual([ks for _, ks in back][:3], [[(2, 0.0)], [(2, 1.0)], [(2, 2.0)]])
        self.assertEqual(back[-1][1], [])

    def test_a_skill_keeps_its_pacing_and_a_still_becomes_a_short_run(self):
        from limbus_skins import frames
        t, length, looped = frames.timing([0, 0.2667, 0.3333, 0.4], 0.4167, 8, "S1")
        self.assertEqual((t[0], round(t[-1], 4), looped), (0.0, 0.4, False))     # first on its first, last on its last
        self.assertTrue(all(b > a for a, b in zip(t, t[1:])))
        self.assertGreater(t[1] - t[0], t[-1] - t[-2])                       # the wind-up is still the slow part
        self.assertAlmostEqual(length, 0.4167)
        t, length, looped = frames.timing([0], 0.0167, 2, "gud")
        self.assertEqual((len(t), looped), (2, False))
        self.assertGreater(length, t[-1])
        _, length, looped = frames.timing([0], 0.0167, 12, "idle", 3.6)
        self.assertAlmostEqual(length, 3.6)
        self.assertTrue(looped)
        self.assertTrue(frames.timing([0], 0.0167, 4, "move")[2])

    def test_kinds_by_frame_or_by_clip_name_and_effects_left_alone(self):
        from limbus_skins import frames
        self.assertEqual(frames.clip_kind("Heathclif_NCorp_S1", ["skill1_1", "skill1_2"]), "S1")
        self.assertEqual(frames.clip_kind("Heathclif_NCorp_Move", ["mov"]), "move")
        self.assertEqual(frames.clip_kind("Heathclif_NCorp_Default", ["idle"]), "idle")
        self.assertIsNone(frames.clip_kind("X_S1", ["skill1_1", "skill2_1"]))
        self.assertTrue(frames.effect("S1e"))
        self.assertFalse(frames.effect("idle") or frames.effect("move"))
        src = {"S1": [1, 2], "dmg": [3], "idle": [4]}
        self.assertEqual(frames.pool_for(src, "S4"), [1, 2])
        self.assertEqual(frames.pool_for(src, "dead"), [3])
        self.assertEqual(frames.pool_for(src, "gud"), [4])
        self.assertIsNone(frames.pool_for(src, "S1e"))


class SpineThree(unittest.TestCase):
    """spine.as_v4: Lobotomy Corporation's rigs are Spine 3.5/3.6; read as 4.x every rotation was 0
    and the Apocalypse Bird's attacks stood still (friend, 12-13: "its litteraly just the same image")."""

    def doc(self, keys, version="3.5.51"):
        return {"skeleton": {"spine": version}, "bones": [{"name": "root"}], "slots": [], "skins": [],
                "animations": {"a": {"bones": {"root": {"rotate": keys}}}}}

    def angle(self, doc, t):
        world = spine.pose(copy.deepcopy(doc), anim="a", t=t)[0]["root"]
        return math.degrees(math.atan2(world[2], world[0]))         # (a, b, c, d, x, y): c is the sine

    def test_a_3x_rotation_turns(self):
        d = self.doc([{"time": 0, "angle": 0}, {"time": 1, "angle": 90}])
        self.assertAlmostEqual(self.angle(d, 0.5), 45, places=3)
        self.assertAlmostEqual(self.angle(d, 1.0), 90, places=3)

    def test_it_turns_the_short_way_as_3x_does(self):
        d = self.doc([{"time": 0, "angle": 170}, {"time": 1, "angle": -170}])
        self.assertAlmostEqual(abs(self.angle(d, 0.5)), 180, places=3)       # through 180, not through 0

    def test_its_curves_become_4x_handles_and_4x_docs_are_left_alone(self):
        d = self.doc([{"time": 0, "angle": 0, "curve": [0.25, 0, 0.75, 1]}, {"time": 2, "angle": 100}])
        spine.as_v4(d)
        self.assertEqual(d["animations"]["a"]["bones"]["root"]["rotate"][0]["curve"], [0.5, 0, 1.5, 100])
        self.assertAlmostEqual(self.angle(d, 1.0), 50, places=1)              # a symmetric ease: half way at half time
        four = self.doc([{"time": 0, "value": 0, "curve": [0.5, 0, 1.5, 100]}, {"time": 2, "value": 100}], "4.1.24")
        before = copy.deepcopy(four)
        spine.as_v4(four)
        self.assertEqual(four, before)


class Motion(unittest.TestCase):
    """motion.py: Limbus-style motion from Ruina's still poses (friend, 2026-11-18: "high quality
    animations for the ids we added that make it feel like limbus and not library of ruina")."""

    def figure(self, w=60, h=120):
        from PIL import Image, ImageDraw
        img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.ellipse((w // 2 - 12, 0, w // 2 + 12, 24), fill=(20, 20, 20, 255))         # head
        d.rectangle((w // 2 - 8, 24, w // 2 + 8, h - 1), fill=(30, 30, 30, 255))     # body, feet at the bottom
        d.line((w // 2, 50, 0, 70), fill=(200, 200, 210, 255), width=4)               # a blade held forward (left)
        return img

    def test_every_motion_comes_out_with_its_tag_and_its_feet_on_the_ground(self):
        from limbus_skins import motion
        img = self.figure()
        still = [("Slash", img, (0.5, 0.0), 77.0), ("Hit", img, (0.5, 0.0), 77.0)]
        for kind in ("idle", "move", "gud", "miss", "dmg", "dead", "S1", "S2", "S3"):
            out = motion.animate(kind, still, sin="CRIMSON")
            self.assertTrue(out, kind)
            for name, pic, (px, py), tag in out:
                self.assertEqual(tag, 77.0, kind)
                self.assertTrue(-0.5 < px < 1.5 and -0.2 < py < 0.6, (kind, name, px, py))
                self.assertIsNotNone(pic.getbbox(), (kind, name))

    def test_a_skill_winds_up_strikes_lands_and_recovers(self):
        from limbus_skins import motion
        img = self.figure()
        out = motion.animate("S1", [("Slash", img, (0.5, 0.0), 1.0), ("Penetrate", img, (0.5, 0.0), 1.0)], sin="AZURE")
        names = [n for n, *_ in out]
        self.assertEqual(names, ["Slash_windup", "Slash_strike0", "Slash_impact0", "Penetrate_strike1",
                                 "Penetrate_impact1", "Penetrate_recover"])
        impact = dict((n, p) for n, p, *_ in out)["Slash_impact0"]
        blue = sum(1 for r, g, b, a in impact.getdata() if a > 100 and b > r + 60)
        self.assertEqual(blue, 0)                                    # no glow or hit of ours: only its own drawn effects
        with mock.patch.object(motion, "DRAWN_HITS", True):
            lit = dict((n, p) for n, p, *_ in motion.animate("S1", [("Slash", img, (0.5, 0.0), 1.0)], sin="AZURE"))["Slash_impact0"]
            self.assertGreater(sum(1 for r, g, b, a in lit.getdata() if a > 100 and b > r + 60), 20)
            self.assertGreater(lit.width, img.width)                # drawn in front of the body

    def test_idle_breathes_and_a_motion_drawn_in_many_poses_keeps_them(self):
        from limbus_skins import motion
        img = self.figure()
        idle = motion.animate("idle", [("Default", img, (0.5, 0.0), 1.0)])
        self.assertEqual(len(idle), motion.IDLE_FRAMES)
        self.assertGreater(len({p.size for _, p, *_ in idle}), 1)     # it rises and settles
        many = [(f"Swing{i}", img, (0.5, 0.0), 1.0) for i in range(6)]
        out = motion.animate("S1", many)
        self.assertEqual(len(out), 6)                                # its own frames, one of them the impact
        self.assertEqual(sum(1 for n, *_ in out if n == "Swing3_m3"), 1)

    def test_what_a_pose_draws_names_its_hit(self):
        from limbus_skins import motion
        self.assertEqual(motion.attack_of("GreatSword_S10", motion.SLASH), motion.BLUNT)
        self.assertEqual(motion.attack_of("Penetrate", motion.SLASH), motion.PIERCE)
        self.assertEqual(motion.attack_of("Axe_S8", motion.BLUNT), motion.SLASH)
        self.assertEqual(motion.attack_of("Default", motion.PIERCE), motion.PIERCE)

    def test_a_ruina_source_can_keep_its_poses_as_they_are(self):
        from limbus_skins import lor
        spec = {"bundle": "char/char_421.pres", "prefab": "BlackSilence", "map": {"S1": ["Mace_S9"]}, "motion": False}
        if lor.shipped_poses(spec["bundle"], spec["prefab"], None) is None:
            self.skipTest("Roland's poses aren't in this copy")
        self.assertEqual([f.read().m_Name for f in lor.source_table(spec)["S1"]], ["Mace_S9"])
        spec["motion"] = True
        self.assertEqual(len(lor.source_table(spec)["S1"]), 4)       # wind-up, strike, impact, recovery


class LobotomyRigs(unittest.TestCase):
    """tools/lobrig.py: Lobotomy Corporation rigs posed by their own clips (no install needed here)."""

    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
        import lobrig
        cls.L = lobrig

    def clip(self, words, nstream, const=(), dense=(0, 60.0, 0.0, []), ndense=0, bindings=()):
        return self.L.Clip({"m_MuscleClip": {"m_StartTime": 0.0, "m_StopTime": 1.0, "m_Clip": {"data": {
            "m_StreamedClip": {"curveCount": nstream, "data": words},
            "m_DenseClip": {"m_CurveCount": ndense, "m_FrameCount": dense[0], "m_SampleRate": dense[1],
                            "m_BeginTime": dense[2], "m_SampleArray": dense[3]},
            "m_ConstantClip": {"data": list(const)}}}},
            "m_ClipBindingConstant": {"genericBindings": list(bindings)}})

    def test_a_streamed_curve_is_its_cubic_from_its_last_key(self):
        def key(t, idx, a, b, c, d):                                # a frame of one key, as the clip's words
            return list(struct.unpack("<7I", struct.pack("<fIi4f", t, 1, idx, a, b, c, d)))
        words = key(0.0, 0, 0.0, 0.0, 1.0, 2.0) + key(0.5, 0, 0.0, 0.0, 0.0, 9.0)
        c = self.clip(words, 1, const=[7.0])
        self.assertAlmostEqual(c.value(0, 0.25), 2.25)              # 2 + 1 * 0.25
        self.assertAlmostEqual(c.value(0, 0.75), 9.0)               # the next key from its own time
        self.assertEqual(c.value(1, 0.5), 7.0)                      # past the streamed curves: the constant ones

    def test_bindings_take_their_curves_in_order(self):
        rot = {"path": 1, "attribute": 2, "typeID": 4}
        pos = {"path": 2, "attribute": 1, "typeID": 4}
        on = {"path": 3, "attribute": self.L.ENABLED, "typeID": 212}
        c = self.clip([], 0, const=[0, 0, 0, 1, 5, 6, 7, 0], bindings=[rot, pos, on])
        got = c.sample(0.0)
        self.assertEqual([v for _, v in got], [[0, 0, 0, 1], [5, 6, 7], [0]])

    def test_euler_and_rotation(self):
        q = self.L.euler_quat((0.0, 0.0, 90.0))
        self.assertAlmostEqual(q[2], math.sin(math.pi / 4))
        self.assertAlmostEqual(q[3], math.cos(math.pi / 4))
        m = self.L.trs((1.0, 2.0, 0.0), q, (1.0, 1.0, 1.0))
        x, y, _ = self.L.apply(m, (1.0, 0.0, 0.0))
        self.assertAlmostEqual(x, 1.0)                              # (1,0) turned a quarter, moved by (1,2)
        self.assertAlmostEqual(y, 3.0)

    def test_a_triangle_is_drawn_from_its_texture_and_the_origin_is_kept(self):
        from PIL import Image
        tex = Image.new("RGBA", (8, 8), (200, 10, 10, 255))
        img, (ox, oy) = self.L.draw([((0, 0, 0), tex, [(0.0, 0.0), (1.0, 0.0), (0.0, 1.0)], [(0, 8), (8, 8), (0, 0)])])
        self.assertIsNotNone(img.getbbox())
        self.assertEqual(img.getpixel((10, img.height - 10))[:3], (200, 10, 10))
        self.assertAlmostEqual(oy, 1 - (img.height - 4) / img.height)   # the origin: the triangle's corner

    def test_every_shipped_lobotomy_set_is_named_as_skins_json_asks(self):
        from limbus_skins import build, lor
        for key, s in build.catalog().items():
            for app, body in (s.get("bodies") or {}).items():
                spec = body.get("lor") or {}
                if spec.get("bundle", "").startswith("lobotomy/"):
                    got = lor.shipped_poses(spec["bundle"], spec["prefab"], spec.get("head"))
                    if got is None and not os.path.isdir(os.path.join(os.path.dirname(build.__file__), "data", "lor", spec["prefab"])):
                        continue                                    # a copy without the poses (git): nothing to check
                    self.assertIsNotNone(got, f"{key}: {spec['prefab']} isn't shipped as {spec['bundle']}")
                    wanted = {m.rpartition(":")[2] for ms in spec["map"].values() for m in ms if ":" not in m}
                    self.assertLessEqual(wanted, set(got), f"{key}: {spec['prefab']}")


class Shipped(unittest.TestCase):
    """friend, 2026-11-09: "keep my gebura sprite as global and push thats it and any other external
    id" - what a skin draws from outside the Limbus install ships with limbus-skins."""

    def setUp(self):
        from limbus_skins.build import catalog
        self.skins = catalog()

    def test_every_ruina_body_builds_without_library_of_ruina(self):
        from limbus_skins import lor
        bodies = {k: s["lor"] for k, s in self.skins.items() if s.get("lor")}
        self.assertTrue({"kali", "binah", "baral", "malkuth", "hokma", "apocalypse-bird"} <= set(bodies))
        for key, spec in bodies.items():
            with mock.patch.object(lor.paths, "steam_roots", return_value=[]), \
                    mock.patch.object(lor, "poses", side_effect=AssertionError("read Library of Ruina")):
                table = lor.source_table(dict(spec, motion=False))      # the poses, not their motion
            self.assertEqual(set(table) - {"idle_time"}, set(spec["map"]), key)
            self.assertTrue(all(table[k] for k in spec["map"]), key)

    def test_every_fights_own_ruina_body_ships(self):
        """A body of its own (on a donor) has no game body to keep, so its poses must ship."""
        from limbus_skins import lor
        seen = set()
        for key, s in self.skins.items():
            for app, body in (s.get("bodies") or {}).items():
                spec = body.get("lor") or {}
                if not body.get("donor") or not spec or spec["bundle"] == "mod" or spec["bundle"].startswith("lobotomy/"):
                    continue
                seen.add(key)
                got = lor.shipped_poses(spec["bundle"], spec["prefab"], spec.get("head"))
                self.assertIsNotNone(got, f"{key} {app}: {spec['prefab']} from {spec['bundle']}")
                wanted = {m.rpartition(":")[2] for ms in spec["map"].values() for m in ms if ":" not in m}
                self.assertLessEqual(wanted, set(got), f"{key} {app}")
        self.assertIn("red-mist", seen)

    def test_one_prefab_shipped_two_ways(self):
        from limbus_skins import lor
        small = lor.shipped_poses("char/char_490.pres", "Kali", self.skins["kali"]["lor"]["head"])
        full = lor.shipped_poses("char/char_490.pres", "Kali", None)
        self.assertIsNotNone(small)
        self.assertIsNotNone(full)
        self.assertNotEqual(small["Default"][0].size, full["Default"][0].size)
        self.assertIsNone(lor.shipped_poses("char/char_490.pres", "Kali", {"parts": [], "neck": "x", "scale": 0.5}))

    def test_every_outside_input_ships(self):
        from limbus_skins import art, cards, lor
        with tempfile.TemporaryDirectory() as nobody:            # a player with no art of their own
            for key, s in self.skins.items():
                if s.get("lor"):
                    self.assertIsNotNone(lor.shipped_poses(s["lor"]["bundle"], s["lor"]["prefab"], s["lor"].get("head")), key)
                for name in filter(None, (s.get("card"), s.get("cover_art"))):
                    folder = cards.art_dir(nobody, name)
                    self.assertTrue(os.path.isfile(os.path.join(folder, "normal.png")), f"{key}: {name}")
                    cards.load_art(folder)
            self.assertIsNotNone(art.head_art(nobody, "butterfly-yisang"))

    def test_the_players_own_art_comes_first(self):
        from PIL import Image
        from limbus_skins import art, cards
        with tempfile.TemporaryDirectory() as data:
            mine = os.path.join(data, "art", "cards", "kali")
            os.makedirs(mine)
            Image.new("RGB", (8, 8)).save(os.path.join(mine, "normal.png"))
            self.assertEqual(cards.art_dir(data, "kali"), mine)
            Image.new("RGBA", (8, 8)).save(art.path_for(data, "butterfly-yisang"))
            self.assertEqual(art.head_art(data, "butterfly-yisang"), art.path_for(data, "butterfly-yisang"))

    def test_ruinas_pages_ship_for_the_skins_that_use_them(self):
        from limbus_skins import lortext
        book = lortext.shipped_book()
        self.assertIsNotNone(book)
        with mock.patch.object(lortext, "read_tables", side_effect=AssertionError("read Library of Ruina")):
            for key in [k for k, s in self.skins.items()
                        if lortext.uses_dice(s.get("moves")) or lortext.uses_lor(s.get("texts"))]:
                s = self.skins[key]
                moves = lortext.resolve_moves(s.get("moves") or {}, book)
                self.assertFalse(any("lor_dice" in m for m in moves.values()), key)
                texts = lortext.resolve(s.get("texts") or {}, book)
                self.assertTrue(all(t.get("name") for t in texts.values() if t), key)


class PfpFrames(unittest.TestCase):
    def test_a_cut_out_never_shows_what_lies_in_its_empty_pixels(self):
        from PIL import Image
        from limbus_skins import covers
        im = Image.new("RGBA", (40, 40), (255, 0, 0, 0))              # clear, but red underneath
        im.paste((0, 255, 0, 255), (10, 10, 30, 30))
        out = covers.grounded(im, (40, 40), Image.new("RGB", (40, 40)))
        self.assertEqual(out.mode, "RGB")
        self.assertEqual(out.getpixel((2, 2)), (0, 0, 0))
        self.assertEqual(out.getpixel((20, 20)), (0, 255, 0))

    def test_a_frame_may_run_past_the_picture(self):
        from PIL import Image
        from limbus_skins import covers
        got = covers.framed(Image.new("RGB", (10, 10), (1, 2, 3)), [5, 5, 10])
        self.assertEqual((got.size, got.getpixel((0, 0)), got.getpixel((9, 9))[3]), ((10, 10), (1, 2, 3, 255), 0))
        with self.assertRaises(covers.CoverError):
            covers.framed(Image.new("RGB", (4, 4)), [0, 0, 0])

    def test_the_fights_bodies_ship(self):
        """Each drawn body of the shipped fights has its poses in the package: a stranger has no Library of Ruina."""
        from limbus_skins import build, lor
        with open(os.path.join(os.path.dirname(build.__file__), "data", "skins.json"), encoding="utf-8") as f:
            fights = json.load(f)["fights"]
        root = os.path.join(os.path.dirname(build.__file__), "data", "lor")
        shipped = {(d["bundle"], d["prefab"]) for d in (json.load(open(p, encoding="utf-8")) for p in glob.glob(os.path.join(root, "*", "poses.json")))}
        for key, f in fights.items():
            for app, b in (f.get("bodies") or {}).items():
                if b.get("lor"):
                    self.assertIn((b["lor"]["bundle"], b["lor"]["prefab"]), shipped, f"{key}: {app}")


class Purgatorio(unittest.TestCase):
    from limbus_skins import build, helpers
    SPEC = {"part": 2, "region": "p", "title": "Purgatorio",
            "cantos": [{"subchapter": 201, "chapter": "Canto I", "chaptertitle": "A",
                        "stages": [{"fight": "a", "node": 20101, "enter": "PG201A", "title": "A"}]},
                       {"subchapter": 202, "chapter": "Canto II",
                        "stages": [{"fight": "b", "node": 20201, "title": "B", "desc": "bee"}]},
                       {"subchapter": 203, "stages": [{"fight": "c", "node": 20301}]}]}
    FIGHT = {"records": {"battle-exp-dungeon": {"18": {"waveList": [{"unitList": []}], "stageScriptList": ["Refill"],
                                                         "participantInfo": {"min": 1, "max": 7}}}}}

    def test_cantos_of_stages_like_inferno(self):
        r = self.build.purgatorio_records(self.SPEC, {"a": self.FIGHT, "b": self.FIGHT})
        self.assertEqual(set(r), {"part", "battle-story"})
        self.assertEqual(set(r["battle-story"]), {20101, 20201})               # c isn't being built: no stage
        st = r["battle-story"][20101]
        self.assertEqual(st[self.helpers.CLONE], self.build.PG_BASE_STAGE)
        self.assertEqual(st["story"], {"enter": ["PG201A"]})
        self.assertEqual(st["waveList"], [{"unitList": []}])
        part = r["part"][2]
        self.assertEqual(part[self.helpers.CLONE], 1)
        cantos = part["subchapterList"]
        self.assertEqual([(c["id"], [n["nodeId"] for n in c["stageNodeList"]]) for c in cantos], [(201, [20101]), (202, [20201])])
        self.assertEqual((cantos[0]["nextSubchapterid"], cantos[1]["nextSubchapterid"]), (202, 0))   # one leads to the next
        self.assertEqual(part["subchapterUIList"], [{"chapterId": 2, "subchapterId": s, "type": "MAIN"} for s in (201, 202)])

    def test_no_story_drops_the_base_stages(self):
        r = self.build.purgatorio_records(self.SPEC, {"b": self.FIGHT})
        self.assertEqual(r["battle-story"][20201]["story"], self.helpers.DROP)  # not the tutorial's story

    def test_mid_battle_scenes_get_a_stage_script_to_play_them(self):
        bare = {"records": {"battle-exp-dungeon": {"3": {"waveList": [{"unitList": []}]}}},
                "story": [{"when": "pray", "unit": 1, "scene": "WI302P"}]}
        r = self.build.purgatorio_records(self.SPEC, {"a": bare, "b": dict(self.FIGHT, story=bare["story"]), "c": dict(bare, story=[])})
        st = r["battle-story"]
        self.assertEqual(st[20101]["stageScriptList"], ["Normal"])           # the EXP stage had none: CallStory needs one
        self.assertEqual(st[20101]["story"]["others"], [{"phase": "AFTER_ROUND_END", "storyIndex": 0, "storyID": "WI302P"}])
        self.assertEqual(st[20201]["stageScriptList"], ["Refill_Abnormality"])   # its own, the focused encounters' kind
        self.assertEqual(st[20301]["stageScriptList"], [])                   # no scenes: none added

    ENEMY = {"id": 90143, "appearance": "Body", "associationList": ["T_CORP"], "unitKeywordList": ["SMALL"], "level": 3,
             "slotWeightConditionList": ["Default1"], "hp": {"defaultStat": 81, "incrementByLevel": 2.79}, "defCorrection": 7,
             "minSpeedList": [1], "maxSpeedList": [5], "breakSection": {"sectionList": [70, 0]}, "mp": 45, "lowMorale": -20,
             "panic": -45, "panicType": 1005, "resistInfo": {"atkResistList": []}, "startActionSlotNumList": [1, 2, 2],
             "maxActionSlotNum": 3, "attributeList": [{"skillId": 1, "number": 1}, {"skillId": 2, "number": 0}],
             "passiveSet": {"passiveIdList": [5]}, "patternID": "TCorpNormal"}

    def test_a_parts_stages_are_focused_encounters(self):
        h, b = self.helpers, self.build
        fight = {"records": {"battle-exp-dungeon": {"18": {"waveList": [{"unitList": [{"unitID": 98837, "unitCount": 1}]}]}}}}
        r = b.purgatorio_records(self.SPEC, {"a": fight})
        st = r["battle-story"][20101]
        self.assertEqual(st["stageType"], "Abnormality")
        self.assertEqual(st["waveList"][0]["unitList"], [{"unitID": 88837, "unitCount": 1}])   # the game looks an id up among enemies first
        self.assertEqual(fight["records"]["battle-exp-dungeon"]["18"]["waveList"][0]["unitList"][0]["unitID"], 98837)   # the EXP door as it was
        edits = dict(r, enemy={98837: {h.CLONE: 90143, "hp": {"defaultStat": 4200, "incrementByLevel": 55}, "+passives": [817402]}})
        got = b.focus_records(edits, lambda i: self.ENEMY, [{"unit": 98837, "skills": [[1, 9], [2, 2]]}])
        unit, part = got["abnormality-unit"][88837], got["abnormality-part"][8883701]
        self.assertTrue(unit["isOriginNormalEnemy"])
        self.assertEqual((unit["abnormalityPartList"], unit["nameID"], unit["appearance"]), ([8883701], 98837, "Body"))
        self.assertEqual(unit["hp"], part["hp"])
        self.assertEqual(unit["hp"]["defaultStat"], 4200)
        self.assertEqual(unit["passiveSet"], {"passiveIdList": [5, 817402]})
        self.assertEqual((unit["startActionSlotNum"], unit["maxActionSlotNum"], unit["patternID"]), (1, 3, "AutoPickAllUnlocked"))
        self.assertEqual(unit["attributeList"], [{"skillId": 1, "number": 1}, {"skillId": 2, "number": 0}, {"skillId": 9, "number": 0}])
        self.assertEqual((part["minSpeedList"], part["maxSpeedList"], part["breakSection"], part["defCorrection"]), ([1], [5], {"sectionList": [70, 0]}, 7))
        self.assertEqual(self.ENEMY["passiveSet"], {"passiveIdList": [5]})   # the game's record untouched
        self.assertEqual(b.focus_records({"battle-story": {1: {"stageType": "Normal", "waveList": []}}}, None), {})

    def test_a_focused_enemys_skills_name_its_body(self):
        h = self.helpers                                                  # without it the game drops the skill: no moves
        lv = h.body_linked([{"abilityScriptList": []}, {"defaultValue": 5}, {"abilityScriptList": [{"scriptName": "X"}]}])
        self.assertEqual([[a["scriptName"] for a in l.get("abilityScriptList", [])] for l in lv], [["EmptyBody"], [], ["X", "EmptyBody"]])
        self.assertEqual(h.body_linked(h.body_linked([{}])), [{"abilityScriptList": [{"scriptName": "EmptyBody"}]}])
        unit, _ = h.focused(dict(self.ENEMY, id=98801, defenseSkillIDList=[7]), [9])
        self.assertEqual(h.focus_skills(unit), {1, 2, 7, 9})

    def test_an_enemy_with_a_pattern_keeps_it_when_focused(self):
        rec = dict(self.ENEMY, id=98801, patternID="PickByPattern_Enemy", patternList=[{"slotList": []}], hasMp=False, mp=0)
        unit, part = self.helpers.focused(rec)
        self.assertEqual((unit[88801]["patternID"], unit[88801]["patternList"]), ("PickByPattern_Abnormality", [{"slotList": []}]))
        self.assertEqual((unit[88801]["hasMp"], unit[88801]["mp"], part[8880101]["spreadMpEffectToAbnormality"]), (False, 0, "false"))
        with self.assertRaises(ValueError):
            self.helpers.focus_id(1380)

    def test_every_part_enemy_can_be_focused(self):
        with open(os.path.join(os.path.dirname(self.build.__file__), "data", "skins.json"), encoding="utf-8") as f:
            fights = json.load(f)["fights"]
        for key, f in fights.items():
            for i in (f.get("records") or {}).get("enemy") or {}:
                self.assertEqual(self.helpers.focus_id(i), int(i) - 10000, key)

    def test_a_stage_belongs_to_its_canto(self):
        bad = {"part": 2, "cantos": [{"subchapter": 201, "stages": [{"fight": "a", "node": 20201}]}]}
        with self.assertRaises(ValueError):
            self.build.purgatorio_records(bad, {"a": self.FIGHT})

    def test_nothing_built_nothing_added(self):
        self.assertEqual(self.build.purgatorio_records(self.SPEC, {}), {})

    def test_texts(self):
        t = self.build.purgatorio_texts(self.SPEC, {"a": {}, "b": {}})
        self.assertIn(("part", "part_2", "parttitle", "Purgatorio"), t)
        self.assertIn(("chapter", "chapter_p_201", "chaptertitle", "A"), t)
        self.assertIn(("chapter", "chapter_p_202", "chapter", "Canto II"), t)
        self.assertIn(("node", "20201", "desc", "bee"), t)
        self.assertFalse([x for x in t if x[1] in ("chapter_p_203", "20301")])     # its fight isn't built

    def test_in_skins_json(self):
        cat = self.build.catalog()
        spec = cat["purgatorio"]["purgatorio"]
        fights = {k for k, v in cat.items() if v["kind"] == "fight"}
        stages = [s for c in spec["cantos"] for s in c["stages"]]
        self.assertTrue({s["fight"] for s in stages} <= fights)
        self.assertEqual(len({s["node"] for s in stages}), len(stages))
        self.assertTrue(all(s["node"] // 100 == c["subchapter"] for c in spec["cantos"] for s in c["stages"]))


class BossOfItsOwn(unittest.TestCase):
    from limbus_skins import build

    def test_nothing_of_the_unit_it_was_copied_from(self):
        got = self.build.boss_of_its_own({"passives": [123], "resist": {"SLASH": 0.5, "AZURE": 2}})
        self.assertEqual(got["associationList"], [])                       # no T Corp. badge
        self.assertEqual(got["passiveSet"], {"passiveIdList": [123]})       # only its kit's passives
        res = {r["type"]: r["value"] for lst in got["resistInfo"].values() for r in lst}
        self.assertEqual((res["SLASH"], res["AZURE"], res["HIT"], res["BLACK"]), (0.5, 2, 1, 1))
        self.assertEqual(self.build.boss_of_its_own({})["passiveSet"], {"passiveIdList": []})

    def test_the_copied_bosses_are_their_own(self):
        cat = self.build.catalog()
        for fight in ("ayin", "nothing-there", "blue-reverberation"):
            for e, kit in cat[fight]["kits"].items():
                self.assertTrue(kit.get("own"), f"{fight} {e} still wears its unit's passives")
        ayin = cat["ayin"]
        self.assertEqual(len(ayin["records"]["battle-exp-dungeon"]["19"]["waveList"]), 1)   # Abel, who becomes Abram, X, Adam, Ayin in place (phases)
        self.assertEqual(set(ayin["kits"]), set(ayin["records"]["enemy"]))


class NoDuplicates(unittest.TestCase):
    """Every id the skins give the game is given once."""
    from limbus_skins import build

    def doc(self):
        import collections
        from importlib import resources
        with resources.files("limbus_skins").joinpath("data/skins.json").open(encoding="utf-8") as f:
            return json.load(f, object_pairs_hook=self.build._no_repeats), collections

    def test_a_name_is_one_skin(self):
        self.build.catalog()                             # raises on a key in two sections or written twice

    def test_ids_given_once(self):
        d, collections = self.doc()
        ids = collections.Counter(v["identity"] for v in d["identities"].values() if v.get("identity"))
        self.assertEqual([i for i, n in ids.items() if n > 1], [], "an identity id given twice")
        enemies, stages, bodies, scenes = (collections.Counter() for _ in range(4))
        for f in d["fights"].values():
            enemies.update(list(f["records"].get("enemy", {})))
            stages.update(list(f["records"].get("battle-exp-dungeon", {})))
            bodies.update(list(f.get("bodies", {})))
            scenes.update(l["scene"] for l in f.get("story", []) if l.get("scene"))
        for what, c in (("enemy", enemies), ("EXP stage", stages), ("fight body", bodies), ("fight scene", scenes)):
            self.assertEqual([i for i, n in c.items() if n > 1], [], f"a {what} in two fights")
        self.assertFalse({int(e) for e in enemies} & set(ids), "an enemy id that is an identity's")
        pg = d["rules"]["purgatorio"]["purgatorio"]
        nodes = collections.Counter(s["node"] for c in pg["cantos"] for s in c["stages"])
        story = collections.Counter(x for c in pg["cantos"] for s in c["stages"] for x in (s.get("enter"), s.get("exit")) if x)
        self.assertEqual([i for i, n in (nodes + story).items() if n > 1], [], "a Purgatorio stage or story given twice")
        self.assertFalse(set(story) & set(scenes), "a Purgatorio story that is also a fight's scene")


class StoryBackgrounds(unittest.TestCase):
    from limbus_skins import build

    def test_keter_lines_with_a_catch_all(self):
        from PIL import Image
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "backgrounds", "src"))
            Image.new("RGB", (32, 18), (200, 180, 90)).save(os.path.join(d, "backgrounds", "src", "k0.png"))
            spec = {"keter": {"scenes": ["AY_", "PG205"], "default": "k0.png", "map": {"white": "k0.png", "story_Carmen": "k9.png"}}}
            lines, missing = self.build.build_backgrounds(spec, d, os.path.join(d, "out"))
            self.assertIn(("AY_", "*", "k0.pic"), lines)                 # anything else in an Ayin scene: the default
            self.assertIn(("PG205", "white", "k0.pic"), lines)
            self.assertEqual(missing, ["k9.png"])                        # a picture not there: left out, said
            self.assertTrue(os.path.isfile(os.path.join(d, "out", "k0.pic")))
            with self.assertRaises(ValueError):
                self.build.build_backgrounds({"x": {"scenes": ["A"], "map": {"../x": "k0.png"}}}, d, os.path.join(d, "o2"))


class CoinColour(unittest.TestCase):
    from limbus_skins import helpers

    def test_every_coin_of_every_level(self):
        rec = {"id": 1, "skillData": [{"coinList": [{"color": "GREY"}, {}]}, {"coinList": [{"color": "GREY"}]}]}
        got = self.helpers.coin_color(rec, "PURPLE")
        self.assertEqual([c.get("color") for lv in got["skillData"] for c in lv["coinList"]], ["PURPLE"] * 3)
        self.assertEqual(rec["skillData"][0]["coinList"][0]["color"], "GREY")      # the original left alone


class ReviewFixes(unittest.TestCase):
    from limbus_skins import build, helpers

    def test_pattern_skills_named(self):
        pat = [{"slotList": [{"skillParentList": [{"skillChildList": [{"skillID": 901, "chance": 1}, {"skillID": -1}]}]},
                             {"skillParentList": [{"skillChildList": [{"skillID": 902}]}]}]}]
        self.assertEqual(self.helpers.pattern_skills(pat), {901, 902})
        # a kit's own copies remapped, a stock skill it really has left as it is (no ValueError)
        moves_to = {**{i: i for i in self.helpers.pattern_skills(pat)}, 901: 9880101}
        got = self.helpers.remap_pattern(pat, moves_to)
        ids = [c["skillID"] for sl in got[0]["slotList"] for par in sl["skillParentList"] for c in par["skillChildList"]]
        self.assertEqual(ids, [9880101, -1, 902])

    def test_fight_names_the_client_reads(self):
        self.assertTrue(all(re.fullmatch(r"[a-z0-9-]{1,60}", k) for k, v in self.build.catalog().items() if v["kind"] == "fight"))


class Sturdy(unittest.TestCase):
    """2026-11-30, friend: "make the code ... vetted and not break down"."""

    def test_two_at_once_wait_for_each_other(self):
        from limbus_skins.locks import Lock
        with tempfile.TemporaryDirectory() as tmp:
            a, b, said = Lock(tmp), Lock(tmp), []
            self.assertTrue(a.acquire(log=said.append))
            self.assertTrue(a.acquire(log=said.append))             # ours already
            self.assertFalse(b.acquire(log=said.append, timeout=0.1, every=0.02))
            self.assertEqual(len(said), 1)
            a.release()
            self.assertTrue(b.acquire(log=said.append, timeout=0.1))
            b.release()
            self.assertEqual(len(said), 1)

    def test_a_command_frees_the_lock_however_it_ends(self):
        from limbus_skins.locks import Lock
        with tempfile.TemporaryDirectory() as tmp:
            env = {"XDG_CONFIG_HOME": tmp, "XDG_DATA_HOME": tmp, "APPDATA": tmp, "LOCALAPPDATA": tmp,
                   "LIMBUS_GAME": os.path.join(tmp, "nowhere"), "LIMBUS_CACHE": os.path.join(tmp, "nowhere")}
            with mock.patch.dict(os.environ, env), mock.patch("sys.stdout"), mock.patch("sys.stderr"):
                with self.assertRaises(SystemExit):
                    cli.main(["build", "all"])
                self.assertTrue(Lock(os.path.join(tmp, "limbus-skins")).acquire(timeout=0))

    def test_the_game_is_its_exe_not_its_name(self):
        for words in ([b"Z:\\home\\x\\Limbus Company\\LimbusCompany.exe"], [b"LimbusCompany.exe"],
                      [b"/x/proton", b"waitforexitandrun", b"/x/Limbus Company/LimbusCompany.exe"],
                      [b"C:\\Program Files (x86)\\Steam\\LimbusCompany.exe", b"-a"]):
            self.assertTrue(mods.runs_game(b"\0".join(words) + b"\0"), words)
        for words in ([b"grep", b"LimbusCompany.exe"], [b"sh", b"-c", b"ls /x/LimbusCompany.exe"], [b""],
                      [b"pgrep", b"-f", b"LimbusCompany[.]exe"], [b"vim", b"/x/LimbusCompany.exe.txt"]):
            self.assertFalse(mods.runs_game(b"\0".join(words) + b"\0"), words)

    def test_unreadable_settings_are_kept_aside(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "limbus-skins"))
            path = os.path.join(tmp, "limbus-skins", "state.json")
            with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": tmp, "XDG_DATA_HOME": tmp, "APPDATA": tmp, "LOCALAPPDATA": tmp}), \
                    mock.patch("sys.stderr"):
                for text in ('{"on": ["aha', "[]"):
                    with open(path, "w") as f:
                        f.write(text)
                    self.assertEqual(cli._state()[0], {"on": [], "boss": []})
                    with open(path + ".bad") as f:
                        self.assertEqual(f.read(), text)
                with open(path, "w") as f:
                    f.write('{"on": "ahab", "boss": ["kira", 3]}')
                self.assertEqual(cli._state()[0], {"on": [], "boss": ["kira"]})

    def test_what_was_refused_is_not_rebuilt_at_every_launch(self):
        from limbus_skins.build import FORMAT, broken_setting, buffs_key
        sk = {"kira": {"identity": 10814, "kind": "helper"}, "niko": {"identity": 10101, "kind": "helper"}}
        with tempfile.TemporaryDirectory() as tmp:
            cache, h = os.path.join(tmp, "cache"), os.path.join(tmp, "data", "built", "helpers")
            os.makedirs(os.path.join(cache, "a", "b"))
            os.makedirs(h)
            man = {"format": FORMAT, "files": ["a/b"], "skins": ["kira"], "skills": [], "buffs": buffs_key(broken_setting())}

            def need(keys, **more):
                with open(os.path.join(h, "manifest.json"), "w") as f:
                    json.dump(dict(man, **more), f)
                return sorted(cli._need_build(keys, sk, os.path.join(tmp, "data"), cache))
            self.assertEqual(need(["kira", "niko"]), ["kira", "niko"])          # never tried: built
            self.assertEqual(need(["kira", "niko"], failed=["niko"]), [])       # tried and refused: left
            self.assertEqual(need(["kira"], failed=["niko"]), [])               # ...and turned off since
            self.assertEqual(need(["niko"], failed=["niko"]), ["niko"])         # kira off: it must leave the file
            self.assertEqual(need(["kira", "niko"], failed=["niko"], format=0), ["kira", "niko"])

    def test_building_some_keeps_the_others_in_the_shared_file(self):
        sk = {"kira": {"identity": 10814, "kind": "helper"}, "niko": {"identity": 10101, "kind": "helper"},
              "ahab": {"identity": 10808, "kind": "tint"}}
        st = {"on": ["kira", "niko", "ahab"], "boss": []}
        self.assertEqual(cli.with_shared(["kira"], st, sk), ["kira", "niko"])
        self.assertEqual(cli.with_shared(["ahab"], st, sk), ["ahab"])

    def test_a_build_that_stops_plays_with_the_last_good_one(self):
        from limbus_skins import build
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(build, "build", side_effect=struct.error("torn")), \
                mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            with self.assertRaises(SystemExit):
                cli.build_for_session(["x"], "g", "c", tmp, set())
            os.makedirs(os.path.join(tmp, "built", "helpers"))
            with open(os.path.join(tmp, "built", "helpers", "manifest.json"), "w") as f:
                json.dump({"format": build.FORMAT}, f)
            cli.build_for_session(["x"], "g", "c", tmp, set())
            self.assertIn("torn", err.getvalue())
            with open(os.path.join(tmp, "build-errors.log")) as f:
                self.assertIn("struct.error: torn", f.read())

    def test_a_new_build_never_writes_into_the_file_a_session_links_to(self):
        from limbus_skins import build
        with tempfile.TemporaryDirectory() as tmp:
            cache = os.path.join(tmp, "cache")
            os.makedirs(os.path.join(cache, "a", "b"))
            stock = os.path.join(cache, "a", "b", "__data")
            with open(stock, "wb") as f:
                f.write(fake_bundle())
            out, live = os.path.join(tmp, "out"), os.path.join(tmp, "live")
            build._write(out, cache, stock, fake_bundle(b"\x03" * 500))
            os.link(os.path.join(out, "files", "a", "b", "__data"), live)
            with open(live, "rb") as f:
                was = f.read()
            build._write(out, cache, stock, fake_bundle(b"\x04" * 500))
            with open(live, "rb") as f:
                self.assertEqual(f.read(), was)

    def test_a_picture_of_the_same_size_replaces_a_newer_one(self):
        from limbus_skins import client
        with tempfile.TemporaryDirectory() as tmp:
            a, b, out = (os.path.join(tmp, n) for n in ("a", "b", "out"))
            for p, body, t in ((a, b"newer", 2000), (b, b"older", 1000)):
                with open(p, "wb") as f:
                    f.write(body)
                os.utime(p, (t, t))
            client._sync(out, {"x.pic": a})
            os.makedirs(os.path.join(out, "sub"))                   # a folder of someone else's: left
            client._sync(out, {"x.pic": b})
            with open(os.path.join(out, "x.pic"), "rb") as f:
                self.assertEqual(f.read(), b"older")

    def test_local_skins_join_the_catalog_and_never_ship(self):
        from limbus_skins import build
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "local-skins.json")
            with open(p, "w") as f:
                json.dump({"identities": {"mine": {"identity": 10460, "base": 10401, "becomes": "x"}}}, f)
            with mock.patch.dict(os.environ, {"LIMBUS_SKINS_LOCAL": p}):
                self.assertIn("mine", build.catalog())
            self.assertNotIn("mine", build.catalog())

    def test_a_shipped_workshop_skin_needs_no_mod_folder(self):
        from limbus_skins import build
        sk = {"a": {"identity": 0, "kind": "identity", "lor": {"bundle": "mod", "prefab": "ayin-player"}}}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"LIMBUS_SKINS_MODS": tmp}):
            self.assertEqual(build.lacking(sk, tmp), {})

    def test_a_flurry_lands_every_weapon(self):
        from PIL import Image
        from limbus_skins import motion
        poses = [(n, Image.new("RGBA", (40, 80), (9, 9, 9, 255)), (0.5, 0.0), 1) for n in ("Revolver_S1", "Axe_S8", "Mace_S9")]
        names = [f[0] for f in motion.animate("S3", poses, chain=True)]
        self.assertEqual([n for n in names if "_blow" in n], ["Revolver_S1_blow0", "Axe_S8_blow1", "Mace_S9_blow2"])
        self.assertTrue(names[0].endswith("_windup") and names[-1].endswith("_recover"))
        self.assertEqual(sum("_finish" in n for n in names), 2)

    def test_a_skin_whose_mod_is_not_here_is_out_of_sight_and_comes_back(self):
        from limbus_skins import build
        sk = {"ahab": {"identity": 10808, "kind": "repaint", "becomes": "Ahab"},
              "verrrrity": {"identity": 11150, "kind": "identity", "mod": {"folder": "Verrrrity"}},
              "ayin": {"identity": 0, "kind": "fight", "bodies": {"x": {"lor": {"bundle": "mod", "prefab": "nobody-here"}}}}}
        self.assertEqual(build.mods_needed(sk["ayin"]), (set(), {"nobody-here"}))
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(cli.paths, "home_dirs", return_value=(tmp, tmp)), \
                mock.patch.dict(os.environ, {"LIMBUS_SKINS_MODS": os.path.join(tmp, "mods"), "LIMBUS_SKINS_PATCHLC": ""}):
            st = {"on": ["ahab", "verrrrity", "ayin"], "boss": []}
            visible, locked = cli.unlocked(sk, st)
            self.assertEqual((sorted(visible), locked, st["on"]), (["ahab"], {"verrrrity", "ayin"}, ["ahab"]))
            with self.assertRaises(SystemExit) as e:
                cli.refuse_locked(["ayin"], locked, sk)
            self.assertIn("made from a mod", str(e.exception))
            cli._save_state(st)
            for p in ("Verrrrity/files/a/b/__data", "nobody-here/poses/poses.json"):
                os.makedirs(os.path.dirname(os.path.join(tmp, "mods", p)))
                open(os.path.join(tmp, "mods", p), "w").close()
            st, _, _ = cli._state()
            visible, locked = cli.unlocked(sk, st)
            self.assertEqual((sorted(visible), locked, sorted(st["on"])), (["ahab", "ayin", "verrrrity"], set(), ["ahab", "ayin", "verrrrity"]))

    def test_a_fight_wears_the_identity_that_is_there_or_is_left_out(self):
        from limbus_skins import build
        sk = {"mod": {"identity": 10151}, "ours": {"identity": 10130}}

        def fight():
            return {"key": "f", "records": {"enemy": {"98812": {"appearance": "10151_RolandAppearance"}}},
                    "kits": {"98812": {"skills_of": 10151, "wears": ["mod", "ours"]}}}
        f = fight()
        self.assertIsNone(build.dress_fight(f, sk, {"mod": ["10151_RolandAppearance"], "ours": ["10130_RolandAppearance"]}))
        self.assertEqual((f["records"]["enemy"]["98812"]["appearance"], f["kits"]["98812"]["skills_of"]), ("10151_RolandAppearance", 10151))
        f = fight()
        self.assertIsNone(build.dress_fight(f, sk, {"ours": ["10130_RolandAppearance"]}))
        self.assertEqual((f["records"]["enemy"]["98812"]["appearance"], f["kits"]["98812"]["skills_of"]), ("10130_RolandAppearance", 10130))
        self.assertIn("mod or ours", build.dress_fight(fight(), sk, {}))

    def test_every_fight_names_what_its_enemies_wear(self):
        from limbus_skins.build import catalog
        sk = catalog()
        own = {str(s["identity"]): k for k, s in sk.items() if s["kind"] == "identity"}
        for k, s in sk.items():
            if s["kind"] != "fight":
                continue
            bodies = set(s.get("bodies") or {})
            for e, r in (s.get("records", {}).get("enemy") or {}).items():
                app = r.get("appearance") or ""
                if app not in bodies and app.split("_")[0] in own:
                    self.assertIn(own[app.split("_")[0]], s["kits"][e].get("wears") or [], f"{k} {e}")
            for e, kit in (s.get("kits") or {}).items():
                for w in kit.get("wears") or []:
                    self.assertIn(w, sk)

    def test_the_bodies_are_found_without_helper_processes_too(self):
        import concurrent.futures
        from limbus_skins import game
        with tempfile.TemporaryDirectory() as tmp:
            for h in ("1" * 32, "2" * 32):
                os.makedirs(os.path.join(tmp, "c", "a" * 32, h))
                open(os.path.join(tmp, "c", "a" * 32, h, "__data"), "w").close()
            said = []
            with mock.patch.object(concurrent.futures, "ProcessPoolExecutor", side_effect=OSError("none here")), \
                    mock.patch.object(game, "catalog_names", return_value={}), \
                    mock.patch.object(game, "scan_bundle", side_effect=lambda p: (p, ["B" + os.path.basename(os.path.dirname(p))[0]])):
                bodies, _ = game.body_index("g", os.path.join(tmp, "c"), os.path.join(tmp, "d", "bodies.json"), log=said.append)
            self.assertEqual(bodies, {"B1": "1" * 32, "B2": "2" * 32})
            self.assertIn("one at a time", said[-1])

    def test_a_local_identity_keeps_its_own_numbers(self):
        from limbus_skins import build
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "local.json")
            with open(p, "w") as f:
                json.dump({"identities": {"r": {"identity": 10153, "buffs": {"balance": False, "coin": 0}}}}, f)
            with mock.patch.dict(os.environ, {"LIMBUS_SKINS_LOCAL": p}):
                self.assertEqual(build.broken_setting()["per"][10153], {"balance": False, "coin": 0})

    def test_a_voiceless_identity_is_muted_and_draws_its_own_icons(self):
        from PIL import Image
        from limbus_skins import build, client
        s = {"key": "r", "identity": 10153, "kind": "identity", "voiceless": True}
        with tempfile.TemporaryDirectory() as tmp:
            body = os.path.join(tmp, "built", "r.body")
            os.makedirs(body)
            os.makedirs(os.path.join(tmp, "art", "skillicons"))
            Image.new("RGBA", (64, 64), (200, 20, 20, 255)).save(os.path.join(tmp, "art", "skillicons", "01.png"))
            names = build.skill_icons(s, {"01": "~art/skillicons/01.png"}, lambda rel: build.art_picture(tmp, rel), body)
            self.assertEqual(names, ["1015301.dxt"])
            with open(os.path.join(body, "manifest.json"), "w") as f:
                json.dump({"kind": "body", "skins": ["r"], "bodies": [], "icons": names}, f)
            self.assertTrue(build.silences_donor(s, tmp))
            self.assertEqual(build.voice_pack(s, tmp, os.path.join(tmp, "built")), "no voice")
            self.assertEqual(client.voice_packs(tmp, {"r"}), ("mute\t10153\n", {}))
            self.assertEqual(list(client.skill_icons(tmp, {"r"})), names)
            with self.assertRaises(ValueError):
                build.art_picture(tmp, "../x.png")

    def test_a_dress_brings_its_voices(self):
        from limbus_skins import build, client
        doc = {"mute": True, "skills": {"1011505": ["a.ogg"], "1015130": ["b.ogg"]}, "attacks": {"1011501": ["b.ogg"], "1015101": ["b.ogg"]}, "lines": {"battle_kill_{id}": ["kill.ogg"], "formation_10115": ["a.ogg", "b.ogg"]}, "sp": {"at": -45, "files": ["a.ogg"]}}
        s = {"key": "r", "identity": 10115, "kind": "dress", "voices": "pack", "mod": {"folder": "pack"}}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"LIMBUS_SKINS_MODS": os.path.join(tmp, "mods")}), \
                mock.patch.object(build, "SHIPPED_MODS", os.path.join(tmp, "shipped")):
            src, body = os.path.join(tmp, "mods", "pack", "voices"), os.path.join(tmp, "built", "r.body")
            os.makedirs(src)
            os.makedirs(body)
            self.assertEqual(build.lacking({"r": s}, tmp), {"r": "pack"})
            for n in ("kill.ogg", "a.ogg", "b.ogg"):
                with open(os.path.join(src, n), "w") as f:
                    f.write(n)

            def put(d):
                with open(os.path.join(src, "voices.json"), "w") as f:
                    json.dump(d, f)
                with open(os.path.join(body, "manifest.json"), "w") as f:
                    json.dump({"kind": "body", "skins": ["r"], "bodies": []}, f)
            put(doc)
            self.assertTrue(build.voices_there(s, os.path.join(tmp, "mods")))
            self.assertIn("3 voice lines", build.voice_pack(s, tmp, os.path.join(tmp, "built")))
            text, files = client.voice_packs(tmp, {"r"})
            self.assertEqual(text, "mute\t10115\nsay\t10115\tbattle_kill_10115\tkill.ogg\nsay\t10115\tformation_10115\ta.ogg|b.ogg\nskill\t10115\t1011505\ta.ogg\nattack\t10115\t1011501\tb.ogg\nsp\t10115\t-45\ta.ogg\n")
            self.assertEqual(sorted(files), ["a.ogg", "b.ogg", "kill.ogg"])
            self.assertEqual(client.voice_packs(tmp, set()), ("", {}))                # off: the game's own voice
            for bad in ({"lines": {"../x": ["a.ogg"]}}, {"lines": {"k": ["../a.ogg"]}}, {"sp": {"at": -450, "files": ["a.ogg"]}}, {"lines": {"k": ["a.exe"]}}):
                put(bad)
                with self.assertRaises(ValueError):
                    build.voice_pack(s, tmp, os.path.join(tmp, "built"))

    def test_the_two_rolands_are_one_choice(self):
        from limbus_skins.build import catalog
        sk = catalog()
        st = {"on": ["roland-elite-redux-v1"], "boss": []}
        self.assertEqual({sk[k]["identity"] for k in ("roland-elite-redux-v1", "roland-elite-redux-v2", "roland")}, {10115})
        self.assertEqual(cli.one_each(["roland-elite-redux-v1", "roland-elite-redux-v2"], sk), ["roland-elite-redux-v1", "roland-elite-redux-v2"])
        self.assertTrue(st)

    def test_every_identity_may_be_on_at_once_in_the_dev_build(self):
        sk = {"ahab": {"identity": 10808, "kind": "repaint", "dupe_of": "ahab-id"}, "ahab-id": {"identity": 10898, "kind": "identity"},
              "ahab-two": {"identity": 10899, "kind": "identity", "dupe_of": "ahab-id"}}
        with mock.patch.dict(os.environ, {"LIMBUS_SKINS_PATCHLC": ""}):
            self.assertEqual(cli.one_each(["ahab-id", "ahab-two"], sk), ["ahab-id"])
        with mock.patch.dict(os.environ, {"LIMBUS_SKINS_PATCHLC": "1"}):
            self.assertEqual(cli.one_each(["ahab-id", "ahab-two"], sk), ["ahab-id", "ahab-two"])
            self.assertEqual(len(cli.one_each(["ahab-id", "ahab"], sk)), 1)         # a skin and its identity: one still

    def test_changing_the_dress_rebuilds_nothing(self):
        from limbus_skins import client
        from limbus_skins.build import FORMAT, broken_setting, buffs_key
        sk = {"v1": {"identity": 10115, "kind": "dress"}, "v2": {"identity": 10115, "kind": "dress"}, "kira": {"identity": 10814, "kind": "helper"}}
        with tempfile.TemporaryDirectory() as tmp:
            cache, data = os.path.join(tmp, "cache"), os.path.join(tmp, "data")
            os.makedirs(os.path.join(cache, "a", "b"))
            for d in ("helpers", "v1.body", "v2.body"):
                os.makedirs(os.path.join(data, "built", d))
                with open(os.path.join(data, "built", d, "manifest.json"), "w") as f:
                    json.dump({"format": FORMAT, "files": ["a/b"], "skins": ["v1", "kira"], "skills": [], "dresses": {"10115": "v1"},
                               "buffs": buffs_key(broken_setting())}, f)
            for on in (["v1", "kira"], ["v2", "kira"]):
                cli.note_dresses(on, sk, data)
                self.assertEqual(cli._need_build(on, sk, data, cache), [])
                self.assertEqual(client.session_skins(data, {"helpers"}) - {"helpers"}, set(on))
            self.assertEqual(sorted(cli._need_build(["kira"], sk, data, cache)), ["kira"])          # off: it must leave the file
            os.remove(os.path.join(data, "built", "v2.body", "manifest.json"))
            self.assertEqual(sorted(cli._need_build(["v2", "kira"], sk, data, cache)), ["kira", "v2"])

    def test_empty_clips_come_off_their_tracks(self):
        from limbus_skins import ownbody

        class Obj:
            def __init__(self, i, kind, tree):
                self.path_id, self.type, self.tree = i, type("T", (), {"name": kind}), tree

            def read_typetree(self):
                return copy.deepcopy(self.tree)

            def save_typetree(self, t):
                self.tree = t

        def clip(f, i):
            return {"m_Asset": {"m_FileID": f, "m_PathID": i}}
        track = Obj(1, "MonoBehaviour", {"m_Parent": {}, "m_Clips": [clip(0, 2), clip(0, 0), clip(0, 99), clip(1, 99)]})
        other = Obj(2, "MonoBehaviour", {"m_Clips": [clip(0, 0)]})
        env = type("E", (), {"objects": [track, other, Obj(3, "Sprite", {})]})
        self.assertEqual(ownbody.drop_empty_clips(env), 2)
        self.assertEqual(track.tree["m_Clips"], [clip(0, 2), clip(1, 99)])
        self.assertEqual(len(other.tree["m_Clips"]), 1)                 # not a track

        def named(i, name, script, n):
            return Obj(i, "MonoBehaviour", {"m_Name": name, "m_Parent": {}, "m_Clips": [clip(0, 2)] * n,
                                            "m_Script": {"m_FileID": 1, "m_PathID": script}})
        voice, renamed, sound = named(1, "FMOD Custom Track_Voice (1)", 7, 2), named(2, "barks", 7, 1), named(3, "FMOD Custom Track", 8, 3)
        env = type("E", (), {"objects": [voice, renamed, sound, Obj(4, "Sprite", {})]})
        self.assertEqual(ownbody.drop_voices(env), 3)                   # its donor's voice, whatever the track is called
        self.assertEqual((voice.tree["m_Clips"], renamed.tree["m_Clips"], len(sound.tree["m_Clips"])), ([], [], 3))



class PagesKeepTheirAlpha(unittest.TestCase):
    def test_straight_drawings_are_premultiplied_for_a_premultiplied_page(self):
        from PIL import Image
        from limbus_skins import spine
        img = Image.new("RGBA", (40, 40), (0, 0, 0, 0))
        for x in range(40):
            for y in range(10, 30):
                img.putpixel((x, y), (255, 255, 255, 6 * x + 10))
        self.assertTrue(spine.straight(img))
        out = spine.for_page(img, True)
        self.assertFalse(spine.straight(out))
        self.assertIs(spine.for_page(img, False), img)
        self.assertIs(spine.for_page(out, True), out)


class DrawnGuard(unittest.TestCase):
    def test_a_body_without_guard_or_evade_gets_them_from_its_idle(self):
        from types import SimpleNamespace
        from PIL import Image
        from limbus_skins import repaint
        img = Image.new("RGBA", (40, 100), (0, 0, 0, 0))
        img.paste((200, 30, 30, 255), (10, 10, 30, 100))
        sprite = SimpleNamespace(m_Name="idle_0", image=img, m_Pivot=SimpleNamespace(x=0.5, y=0.0), m_PixelsToUnits=100.0)
        reader = SimpleNamespace(read=lambda: sprite, path_id=7)
        for kind in ("gud", "miss"):
            frames = repaint.drawn_from(reader, kind)
            self.assertTrue(frames)
            for f in frames:
                s = f.read()
                self.assertLess(f.path_id, 0)
                self.assertEqual(s.m_PixelsToUnits, 100.0)
                self.assertTrue(0.0 <= s.m_Pivot.x <= 1.0 and 0.0 <= s.m_Pivot.y <= 1.0)
                self.assertGreater(s.image.getchannel("A").getbbox()[3], 50)


class PageSlots(unittest.TestCase):
    """slots.py: Roland of Library of Ruina plays one Ruina page a skill (friend, 12-16: "each of
    his skills takes 1 combat page from lor"; "i want roland lor animations not new ones") - five
    pages on a body made for three, each die's pose held over its own coin."""

    @staticmethod
    def _clip(words, mapping, curves=1, discrete=2):
        return {"m_Name": "X_S1", "m_MuscleClipSize": 100,
                "m_ClipBindingConstant": {"pptrCurveMapping": [{"m_FileID": 0, "m_PathID": p} for p in mapping]},
                "m_MuscleClip": {"m_StartTime": 0.0, "m_StopTime": 1.5,
                                 "m_ValueArrayDelta": [{"m_Start": 0.0, "m_Stop": 0.0} for _ in range(curves + discrete)],
                                 "m_Clip": {"data": {"m_StreamedClip": {"curveCount": curves, "discreteCurveCount": discrete,
                                                                         "data": words}}}}}

    def test_each_coin_holds_its_own_frames(self):
        from limbus_skins import slots
        coins = [(0.0, 0.5), (0.5, 1.0), (1.0, 1.5)]
        self.assertEqual(slots.plan(coins, [1, 1, 1]), [0.0, 0.5, 1.0])
        t = slots.plan(coins, [2, 1, 1], [1, 3, 1, 1])
        self.assertEqual([round(x, 3) for x in t], [0.0, 0.125, 0.5, 1.0])     # the second pose held three times as long
        with self.assertRaises(slots.SlotError):
            slots.plan(coins, [1, 1, 1], [1, 1])
        t = slots.plan([(0.0, 0.0), (0.0, 0.5)], [1, 1])
        self.assertGreater(t[1], t[0])                                        # never two on one instant

    def test_a_slower_coin_keeps_its_camera_at_its_own_pace(self):
        from limbus_skins import slots
        g = slots.slower(4.0, 0.5)
        self.assertEqual((g(0.0), g(0.25), g(0.5)), (0.0, 1.0, 2.0))
        self.assertAlmostEqual(g(0.9167), 2.4167)

    def test_retime_rewrites_the_body_track_alone(self):
        from types import SimpleNamespace
        from limbus_skins import slots
        f = slots._w

        def sprite(name):
            return SimpleNamespace(type=SimpleNamespace(name="Sprite"), read=lambda: SimpleNamespace(m_Name=name))
        objs = {1: sprite("skill3_1"), 2: sprite("skill3_2"), 3: sprite("skill3_2_e1")}
        words = [slots.NEG, 3, 0, 7, 7, 7, f(1.5), 1, 0, 0, 0, f(0.0), 2, 0, 0, 0, f(2.0),
                 f(0.333), 2, 0, 8, 8, 8, f(2.5), 1, 0, 0, 0, f(1.0),
                 f(0.9), 1, 2, 0, 0, 0, f(2.0),
                 slots.INF, 0]
        t = self._clip(words, [1, 2, 3])
        made = []
        ids = slots.retime(objs, t, [(0.0, 0.5), (0.5, 1.0), (1.0, 1.5)], [1, 1, 1], None,
                           lambda k, tpl: made.append((k, tpl)) or 100 + k)
        self.assertEqual(ids, [101, 102, 103])
        self.assertEqual(made, [(1, 1), (2, 1), (3, 1)])                     # copies of the frame it opened on
        self.assertEqual([p["m_PathID"] for p in t["m_ClipBindingConstant"]["pptrCurveMapping"]], [101, 102, 103, 3])
        rows = slots._rows(t["m_MuscleClip"]["m_Clip"]["data"]["m_StreamedClip"]["data"])
        body = [(round(slots._f(tw), 3) if tw != slots.NEG else None, slots._f(ws[3]))
                for tw, ks in rows for c, ws in ks if c == 1]
        self.assertEqual(body, [(None, 0.0), (0.5, 1.0), (1.0, 2.0)])
        slide = [(tw, ws) for tw, ks in rows for c, ws in ks if c == 0]
        self.assertEqual(slide, [(slots.NEG, [7, 7, 7, f(1.5)]), (f(0.333), [8, 8, 8, f(2.5)])])
        effect = [slots._f(ws[3]) for tw, ks in rows for c, ws in ks if c == 2]
        self.assertEqual(effect, [3.0, 3.0])                                  # after the three new frames
        self.assertEqual(rows[-1], (slots.INF, []))
        delta = t["m_MuscleClip"]["m_ValueArrayDelta"]
        self.assertEqual((delta[1], delta[2]), ({"m_Start": 0.0, "m_Stop": 2.0}, {"m_Start": 3.0, "m_Stop": 3.0}))
        self.assertEqual(t["m_MuscleClipSize"], 100 + 4 * (len(t["m_MuscleClip"]["m_Clip"]["data"]["m_StreamedClip"]["data"]) - len(words)))

    def test_a_chained_slot_plays_its_motions_timelines_in_turn(self):
        from limbus_skins import slots
        from limbus_skins.repaint import MOTIONS
        t = lambda *ids: [{"m_FileID": 0, "m_PathID": i} for i in ids]  # noqa: E731
        by = {MOTIONS.index("S1"): {"_motiondetail": MOTIONS.index("S1"), "timelineAssets": t(1), "x": 7},
              MOTIONS.index("S2"): {"_motiondetail": MOTIONS.index("S2"), "timelineAssets": t(2, 3)},
              MOTIONS.index("S5"): {"_motiondetail": MOTIONS.index("S5"), "timelineAssets": t(4, 5, 6)}}
        e = slots.chain(by, "S6", {"chain": ["S1", "S2", "S5"]})
        self.assertEqual((e["_motiondetail"], e["timelineAssets"], e["x"]), (MOTIONS.index("S6"), t(1, 2, 3, 4, 5, 6), 7))
        self.assertEqual(by[MOTIONS.index("S1")]["timelineAssets"], t(1))          # its sources untouched
        for want, spec in (("S6", {"chain": ["S1"]}), ("S6", {"chain": ["S1", "S1"]}), ("S6", {"chain": ["S1", "S3"]}),
                           ("S5", {"chain": ["S1", "S2"]}), ("idle", {"chain": ["S1", "S2"]}),
                           ("S6", {"chain": ["S1", "S2"], "frames": [1]}), ("S6", {"chain": "S1"})):
            with self.assertRaises(slots.SlotError, msg=(want, spec)):
                slots.chain(by, want, spec)

    def test_a_slot_says_what_it_copies_and_how(self):
        from limbus_skins import slots
        self.assertEqual(slots._spec("S4", "S3"), ("S3", 1.0, None, None))
        self.assertEqual(slots._spec("S3", {"frames": [1, 1, 1]}), (None, 1.0, [1, 1, 1], None))
        for bad in ({"like": "S3", "stretch": 9}, {"stretch": 2, "frames": [1]}, {"frames": [0]},
                    {"like": "S3", "holds": [1]}, {}, 3):
            with self.assertRaises(slots.SlotError, msg=bad):
                slots._spec("S5", bad)

    def test_rolands_pages_each_play_their_own_poses(self):
        from limbus_skins import build
        s = build.catalog()["roland-ruina"]
        lor, moves = s["lor"], s["moves"]
        self.assertIs(lor.get("motion"), False)
        self.assertIs(lor.get("effects"), False)
        played = {m["motion"]: n for n, m in moves.items() if n.isdigit()}
        self.assertEqual(sorted(played), ["S1", "S2", "S3", "S4", "S6"])       # five pages, five motions
        coins = {}
        for motion, spec in lor["slots"].items():
            if "chain" in spec:
                continue
            self.assertEqual(sum(spec["frames"]), len(lor["map"][motion]), motion)
            coins[motion] = len(spec["frames"])                                 # a run of poses a coin
        coins["S6"] = sum(coins[m] for m in lor["slots"]["S6"]["chain"])
        self.assertEqual(lor["slots"]["S6"]["chain"], ["S1", "S2", "S3", "S5"])  # Furioso: Wheels, Durandal, Crystal Atelier, the flurry
        for motion, n in played.items():
            self.assertEqual(coins[motion], len(moves[n]["coins"]), motion)
        self.assertEqual(len(lor["slots"]["S5"]["holds"]), len(lor["map"]["S5"]))
        self.assertEqual([moves[n]["lor_dice"] for n in "12345"], [702009, 702007, 702002, 702008, 702010])
        self.assertEqual(lor["map"]["S5"][-1], "Durandal_S14")                  # Furioso ends on Durandal, as Ruina's

    def test_a_held_pose_is_one_drawing_wherever_it_is_used(self):
        from PIL import Image
        from limbus_skins import lor
        img = Image.new("RGBA", (20, 40), (255, 0, 0, 255))
        spec = {"bundle": "x", "prefab": "p", "motion": False, "_poses": {"Default": (img, (0.5, 0.0)), "A": (img, (0.5, 0.0))},
                "map": {"idle": ["Default"], "S1": ["A"], "S2": ["A", "A"]}}
        one = lor.source_table(spec, shared=True)
        self.assertIs(one["S1"][0], one["S2"][0])
        self.assertIs(one["S2"][0], one["S2"][1])
        apart = lor.source_table(spec)
        self.assertIsNot(apart["S1"][0], apart["S2"][0])


class GameCheckOnWindows(unittest.TestCase):
    def test_asks_windows_for_the_names(self):
        """Not through tasklist, whose answer in another language than English broke every session."""
        for names, there in ((["explorer.exe", "limbuscompany.EXE"], True), (["Limbus Private Server.exe"], False), ([], False)):
            with mock.patch.object(mods, "WINDOWS", True), mock.patch.object(mods, "windows_processes", return_value=names):
                self.assertIs(mods.game_running(), there)
        self.assertFalse(hasattr(mods, "subprocess"))


class BodyShiftOnSkill(unittest.TestCase):
    def test_a_skill_rule_and_an_hp_rule_reach_the_ini(self):
        from limbus_skins import client as cl
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "built", "x.body"))
            man = {"kind": "body", "skins": ["x"],
                   "bodies": [{"appearance": "11270_XAppearance"}, {"appearance": "11270_XPhase2Appearance"}],
                   "shifts": [{"from": "11270_XAppearance", "to": "11270_XPhase2Appearance", "skill": 1127001},
                              {"from": "11270_XAppearance", "to": "11270_XPhase2Appearance", "hp": 40},
                              {"from": "11270_XAppearance", "to": "11270_XAppearance", "skill": 1127002}]}
            with open(os.path.join(d, "built", "x.body", "manifest.json"), "w") as f:
                json.dump(man, f)
            self.assertEqual(cl.body_shifts(d, {"x"}), ["11270_XAppearance>11270_XPhase2Appearance#1127001",
                                                        "11270_XAppearance>11270_XPhase2Appearance@40"])
            self.assertEqual(cl.body_shifts(d, {"y"}), [])


class Prayers(unittest.TestCase):
    def test_lines_and_prayers_file(self):
        import json
        import tempfile
        from limbus_skins import build, client
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "built", "giygas")
            os.makedirs(out)
            lines = build.prayer_lines({"prayers": {"unit": 98851, "after": 4000, "damage": 245000, "kill_at_ms": 25400,
                                                    "sinners": ["Yi Sang", {"name": "Faust", "says": "Faust\tprays <b>"}, "Gregor"]}})
            self.assertEqual([(l["who"], l["says"], l["gap"]) for l in lines],
                             [("Yi Sang", "...", 12700), ("Faust", "Faust prays b", 12700), ("Gregor", "...", 12700)])
            with open(os.path.join(out, "manifest.json"), "w") as f:
                json.dump({"kind": "fight", "skins": ["giygas"], "prayers": lines + [{"unit": 1, "after": 1, "damage": 1,
                                                                                     "who": "x", "says": "<y>"}]}, f)
            got = client.fight_prayers(d, {"giygas"})
            self.assertEqual([(u, a, w, n) for u, a, _, w, _, _, n, *_ in got], [(98851, 4000, n, "") for n in ("Yi Sang", "Faust", "Gregor")])
            self.assertEqual(client.fight_prayers(d, {"other"}), [])
            self.assertEqual(build.prayer_lines({}), [])
            self.assertEqual(len(build.prayer_lines({"prayers": {"unit": 7, "after": 1, "damage": 1}})), 12)

    def test_local_backgrounds_join_the_shipped(self):
        import json
        import tempfile
        from limbus_skins import build
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "local-skins.json"), "w") as f:
                json.dump({"backgrounds": {"mine": {"scenes": ["WI302P"], "map": {"wi_x": "wi_x.png"}}}}, f)
            spec = build.backgrounds_spec(d)
            self.assertIn("mine", spec)
            self.assertEqual({k: v for k, v in spec.items() if k != "mine"}, build.backgrounds_spec())

    def test_a_sinner_with_a_picture_casts_a_card(self):
        import tempfile
        from PIL import Image
        from limbus_skins import build, intros
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "art", "cantos"))
            Image.new("RGB", (380, 690), (200, 30, 30)).save(os.path.join(d, "art", "cantos", "Canto_I.png"))
            out = os.path.join(d, "built", "giygas")
            lines = build.prayer_lines({"prayers": {"unit": 98851, "after": 4000, "damage": 76615, "sinners": [
                {"name": "Yi Sang", "picture": "cantos/Canto_I.png"}, {"name": "Dante", "picture": "cantos/none.png"},
                {"name": "Faust", "picture": "../escape.png"}]}}, out, d)
            self.assertEqual([l.get("file") for l in lines], ["prayer-98851-0.pic", None, None])
            self.assertTrue(os.path.isfile(os.path.join(out, "story", "prayer-98851-0.pic")))
            card = intros.prayer_card("Yi Sang", Image.new("RGB", (380, 690), (200, 30, 30)))
            self.assertEqual(card.size, intros.SIZE)
            self.assertEqual(card.getpixel((intros.SIZE[0] // 5, intros.SIZE[1] // 2))[:3], (200, 30, 30))   # the Canto's picture, whole

    def test_a_sinner_with_a_box_plays_a_gif(self):
        import json
        import tempfile
        from PIL import Image
        from limbus_skins import build, client
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "art", "prayers"))
            small = []
            for k in range(10):
                f = Image.new("RGB", (19, 8), (0, 0, 0))
                f.putpixel((k + 3, 3), (255, 255, 255))
                small.append(f)
            path = os.path.join(d, "art", "prayers", "faust.gif")
            big = [f.resize((76, 32), Image.NEAREST) for f in small]
            big[0].save(path, save_all=True, append_images=big[1:], duration=[20, 60] + [20] * 7 + [1500], loop=0)
            sheet, frames, columns, ms = build.box_sheet(path)
            self.assertEqual((sheet.size, frames, columns, ms), ((19 * 8, 8 * 2), 12, 8, 20))    # its own pixels; the held frame three times
            for at, k in ((0, 0), (1, 1), (3, 1), (4, 2), (11, 9)):
                cell = sheet.crop((at % 8 * 19, at // 8 * 8, at % 8 * 19 + 19, at // 8 * 8 + 8)).convert("RGB")
                self.assertEqual(cell.tobytes(), small[k].tobytes(), at)
            out = os.path.join(d, "built", "giygas")
            lines = build.prayer_lines({"prayers": {"unit": 98851, "after": 4000, "damage": 245000, "kill_at_ms": 25400, "sinners": [
                {"name": "Faust", "box": "prayers/faust.gif"}, {"name": "Outis", "box": "prayers/none.gif"}]}}, out, d)
            self.assertEqual([(l.get("file"), l.get("box")) for l in lines], [("prayer-98851-0.pic", [12, 8, 20]), (None, None)])
            for box, want in (([12, 8, 20], (12, 8, 20)), ([12, 13, 20], None), ("x", None)):
                with open(os.path.join(out, "manifest.json"), "w") as f:
                    json.dump({"kind": "fight", "skins": ["giygas"], "prayers": [dict(lines[0], box=box)]}, f)
                got = client.fight_prayers(d, {"giygas"})[0]
                self.assertEqual((got[8], bool(got[6])), (want, want is not None))


class Openings(unittest.TestCase):
    def test_lines_and_openings_file(self):
        import json
        import tempfile
        from limbus_skins import build, client
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "built", "knight")
            os.makedirs(out)
            lines = build.opening_lines({"opening": {"unit": 98850, "music_at": 18667,
                                                     "lines": [{"who": "Dante", "says": "<Tick>\ttock", "at": 0}, {"who": "Outis", "at": 3000}]}})
            self.assertEqual([(l["who"], l["says"], l["at"], l["music_at"]) for l in lines],
                             [("Dante", "Tick tock", 0, 18667), ("Outis", "...", 3000, 18667)])
            with open(os.path.join(out, "manifest.json"), "w") as f:
                json.dump({"kind": "fight", "skins": ["knight"], "opening": lines + [{"unit": 1, "music_at": 0, "at": -1,
                                                                                     "who": "x", "says": "y"}]}, f)
            self.assertEqual(client.fight_openings(d, {"knight"}), [(98850, 18667, 0, "Dante", "Tick tock"),
                                                                    (98850, 18667, 3000, "Outis", "...")])
            self.assertEqual(build.opening_lines({}), [])

    def test_flee(self):
        import json
        import tempfile
        from limbus_skins import build, client
        s = build.with_flight({"k": {"kind": "fight", "flee": {"unit": 98850, "at": 50},
                                     "records": {"enemy": {"98850": {"+passives": [1]}}}}})["k"]
        self.assertEqual(s["records"]["enemy"]["98850"]["+passives"], [1, build.COLD_BODY])
        self.assertTrue(build.has_folder(s))
        for bad in ({"unit": 98850, "at": 100}, {"unit": 0, "at": 50}, {"unit": 98850}):
            with self.assertRaises(ValueError):
                build.with_flight({"k": {"kind": "fight", "flee": bad}})
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "built", "k")
            os.makedirs(out)
            with open(os.path.join(out, "manifest.json"), "w") as f:
                json.dump({"kind": "fight", "skins": ["k"], "flee": [{"unit": 98850, "at": 50}, {"unit": 1, "at": 0},
                                                                     {"unit": "x", "at": 5}]}, f)
            self.assertEqual(client.fight_flights(d, {"k"}), ["98850\t50\n"])

    def test_battle_lines_file(self):
        import json
        import tempfile
        from limbus_skins import build, client
        lines = build.battle_lines({"lines": [{"unit": 98850, "when": "round 2", "who": "Heathcliff", "says": "<Oi>\tget back"},
                                               {"unit": 98850, "when": "hp 50", "who": "Outis"},
                                               {"unit": 98850, "when": "skill 9885003", "who": "Ishmael", "says": "Down!"}]})
        self.assertEqual([(l["cue"], l["n"], l["says"]) for l in lines],
                         [("round", 2, "Oi get back"), ("hp", 50, "..."), ("skill", 9885003, "Down!")])
        for bad in ("hp 101", "round 0", "turn 2", "round x", ""):
            with self.assertRaises(ValueError):
                build.battle_lines({"lines": [{"unit": 1, "when": bad, "who": "a"}]})
        self.assertTrue(build.has_folder({"lines": lines}))
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "built", "knight")
            os.makedirs(out)
            with open(os.path.join(out, "manifest.json"), "w") as f:
                json.dump({"kind": "fight", "skins": ["knight"], "lines": lines + [
                    {"unit": 1, "cue": "hp", "n": 150, "who": "x", "says": "y"},
                    {"unit": 1, "cue": "when", "n": 1, "who": "x", "says": "y"},
                    {"unit": 1, "cue": "round", "n": 1, "who": "x", "says": "a\nb"}]}, f)
            self.assertEqual(client.fight_lines(d, {"knight"}), [(98850, "round", 2, "Heathcliff", "Oi get back"),
                                                                 (98850, "hp", 50, "Outis", "..."),
                                                                 (98850, "skill", 9885003, "Ishmael", "Down!")])


class SceneSongs(unittest.TestCase):
    def test_songs_and_file(self):
        import json
        import tempfile
        from limbus_skins import build, client
        got = build.scene_songs({"scene_songs": {"WI301A": {"file": "knight-breath.ogg"}, "WI302P": {"file": "p.ogg", "keep": True},
                                                 "bad id": {"file": "a.ogg"}, "X": {"file": "../a.ogg"}}})
        self.assertEqual(got, {"WI301A": {"file": "knight-breath.ogg", "keep": False}, "WI302P": {"file": "p.ogg", "keep": True}})
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "built", "what-if"))
            os.makedirs(os.path.join(d, "music"))
            open(os.path.join(d, "music", "p.ogg"), "wb").close()
            with open(os.path.join(d, "built", "what-if", "manifest.json"), "w") as f:
                json.dump({"kind": "stages", "skins": ["what-if"], "scene_songs": got}, f)
            self.assertEqual(client.scene_song_list(d, {"what-if"}), [("WI302P", "p.ogg", os.path.join(d, "music", "p.ogg"), True)])
            self.assertEqual(client.scene_song_list(d, {"other"}), [])


class Floor(unittest.TestCase):
    def test_floor_over_the_bottom(self):
        from PIL import Image
        from limbus_skins.client import with_floor
        out = with_floor(Image.new("RGB", (1920, 1080), (255, 0, 0)), Image.new("RGB", (960, 540), (0, 0, 255)))
        self.assertEqual(out.getpixel((10, 100)), (255, 0, 0))
        self.assertEqual(out.getpixel((10, 1000)), (0, 0, 255))


class LocalFights(unittest.TestCase):
    def test_a_shipped_fight_changed_on_this_machine(self):
        from limbus_skins import build
        stock = build.catalog()["blue-reverberation"]
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "local.json")
            with open(p, "w") as f:
                json.dump({"fight_changes": {"blue-reverberation": {"battlebg": None, "kits": {"98812": {"guards": 3, "moves": {"4": {"copy": None}}}}},
                                             "no-such-fight": {"title": "x"}}}, f)
            with mock.patch.dict(os.environ, {"LIMBUS_SKINS_LOCAL": p}):
                got = build.catalog()
        self.assertNotIn("no-such-fight", got)
        self.assertNotIn("battlebg", got["blue-reverberation"])
        kit, was = got["blue-reverberation"]["kits"]["98812"], stock["kits"]["98812"]
        self.assertEqual(kit["guards"], 3)
        self.assertNotIn("copy", kit["moves"]["4"])
        self.assertEqual(kit["moves"]["4"]["defaultValue"], was["moves"]["4"]["defaultValue"])
        self.assertEqual(kit["moves"]["1"], was["moves"]["1"])

    def test_a_unit_that_picks_by_pattern_deals_none(self):
        from limbus_skins import helpers
        rec = {"attributeList": [{"skillId": 1, "number": 0}, {"skillId": 2, "number": 0}]}
        helpers.deal(rec, {"1": {"coins": [4]}})
        self.assertEqual([a["number"] for a in rec["attributeList"]], [0, 0])
        with self.assertRaises(ValueError):
            helpers.deal(rec, {"1": {"dealt": 0}})

    def test_every_enemy_name_reaches_the_client(self):
        from limbus_skins import build
        for key, f in build.catalog().items():
            if f["kind"] == "fight" and "enemy_names" in f:
                self.assertIsInstance(f["enemy_names"], dict, key)
                self.assertLessEqual(set(f["enemy_names"]), set(f["records"]["enemy"]), key)

    def test_a_fight_on_a_map_of_the_players_own(self):
        from limbus_skins import client
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "maps"))
            open(os.path.join(d, "maps", "floors.bundle"), "wb").close()
            for name, doc in (("ayin", {"kind": "fight", "skins": ["ayin"], "music": {"request": "EnterExpDungeon", "dungeon": 14}}),
                              ("part", {"kind": "stages", "skins": ["part"], "stages": {"ayin": 20501}})):
                os.makedirs(os.path.join(d, "built", name))
                with open(os.path.join(d, "built", name, "manifest.json"), "w") as f:
                    json.dump(doc, f)
            p, live = os.path.join(d, "local.json"), {"ayin", "part"}

            def maps(**m):
                with open(p, "w") as f:
                    json.dump({"maps": {"ayin": m}}, f)
                with mock.patch.dict(os.environ, {"LIMBUS_SKINS_LOCAL": p}):
                    return client.fight_maps(d, live)
            self.assertEqual(maps(bundle="floors.bundle", prefab="A/Keter.prefab"),
                             [("EnterExpDungeon", 14, "floors.bundle", "A/Keter.prefab", False),
                              ("EnterStageBattle", 20501, "floors.bundle", "A/Keter.prefab", False)])
            self.assertTrue(maps(bundle="floors.bundle", prefab="A/Keter.prefab", floor=True)[0][4])
            self.assertEqual(maps(bundle="gone.bundle", prefab="A/Keter.prefab"), [])
            self.assertEqual(maps(bundle="../floors.bundle", prefab="A/Keter.prefab"), [])
            self.assertEqual(maps(bundle="floors.bundle", prefab="../Keter.prefab"), [])
