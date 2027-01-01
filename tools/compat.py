"""The compatibility list: compat/games.json, one entry a game, and the pages made from it.

    python tools/compat.py                 COMPATIBILITY.md and COMPATIBILITY.uk.md from compat/games.json
    python tools/compat.py --check         the JSON well formed and both pages as it makes them (a test: exit 1 if not)
    python tools/compat.py --add ROM.nds…  an entry for each cartridge not there yet (title, code, region, revision
                                           from its header and banner), untested

The pages are never edited by hand: change the JSON and run this. An entry is what one build was seen to do on
the console; a new build is "untested" until someone plays it again (what was seen before stays in last_known).
"""
import argparse
import json
import os
import struct
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, "compat", "games.json")
PAGES = {"en": os.path.join(ROOT, "COMPATIBILITY.md"), "uk": os.path.join(ROOT, "COMPATIBILITY.uk.md")}

# status: (mark, English, Ukrainian, what it means in each), best first
STATUS = {
    "perfect": ("🟢", "Perfect", "Ідеально", "played through, no known problem", "пройдено повністю, відомих проблем немає"),
    "playable": ("🟢", "Playable", "Можна грати", "the game itself was played, as far as \"Seen\" says, with nothing that stops it", "у саму гру грали (скільки саме, каже «Перевірено»), критичних проблем не було"),
    "opens": ("🔵", "Opens well", "Починається добре", "its introduction or first scenes ran with no fault; play itself was not reached", "вступ або перші сцени йдуть без вад; до самої гри перевірка не дійшла"),
    "minor": ("🟡", "Minor issues", "Дрібні вади", "small faults in the picture or sound", "невеликі вади графіки чи звуку"),
    "ingame": ("🟠", "In-game", "У грі", "it plays, with serious problems", "гра йде, але з суттєвими проблемами"),
    "boots": ("🟤", "Boots", "Завантажується", "only its start or menu works", "працює лише початкове завантаження або меню"),
    "crashes": ("🔴", "Crashes", "Вилітає", "a fault ends it, or it hangs", "гра вилітає або зависає"),
    "broken": ("⚫", "Broken", "Не працює", "it does not start", "не запускається"),
    "accessory": ("🟣", "Requires accessory", "Потрібен аксесуар", "it asks for an accessory of its own and goes no further without it", "гра просить власний аксесуар і без нього далі не йде"),
    "inconclusive": ("⚪", "Inconclusive", "Недостатньо даних", "it was run, and too little of it was seen to say", "гру запускали, але побачили замало для висновку"),
    "untested": ("⬜", "Untested", "Не перевірено", "not played with this build", "з цією збіркою не перевірено"),
}
# how much of the game was seen, and by whom: apart from the status, which says only how that much went
DEPTH = {"none": ("the game itself was not reached", "до самої гри не дійшло"), "opening": ("introduction", "вступ"), "start": ("start of the game", "початок гри"), "part": ("a good part", "значна частина"), "all": ("to the end", "до кінця")}
HOW = {"automatic": ("automatic run", "автоматичний прогін"), "manual": ("by hand", "вручну"), "both": ("automatic run, by hand", "автоматично і вручну")}
LEAST = {"perfect": ("all",), "playable": ("start", "part", "all")}            # a status that says so much needs as much seen
PART = {None: "—", "ok": "✅", "minor": "⚠️", "bad": "❌"}          # graphics, audio, save
REGION = {"E": "USA", "P": "EUR", "J": "JPN", "K": "KOR", "D": "GER", "F": "FRA", "S": "ESP", "I": "ITA", "U": "AUS",
          "O": "USA/EUR", "C": "CHN"}
FIELDS = {"title": str, "game_code": str, "region": str, "revision": int, "build": (str, type(None)),
          "tested_at": (str, type(None)), "status": str, "fps_average": (int, float, type(None)),
          "fps_1_percent_low": (int, float, type(None)), "resolution": (str, type(None)), "overclock": bool,
          "graphics": (str, type(None)), "audio": (str, type(None)), "save": (str, type(None)), "issues": list}
OPTIONAL = {"name": str, "last_known": (str, type(None)), "issues_uk": list, "last_known_uk": (str, type(None)),
            "depth": (str, type(None)), "how": (str, type(None)), "minutes": (int, float, type(None)),
            "save_note": str, "save_note_uk": str}              # what the table says of its saves, beside the mark


def load():
    with open(DB, encoding="utf-8") as f:
        return json.load(f)


def problems(games):
    """What is wrong with the list, as lines (none: it is well formed)."""
    out, codes = [], set()
    if not isinstance(games, list):
        return ["not a list of games"]
    for i, g in enumerate(games):
        if not isinstance(g, dict):
            out.append("game %d: not an object" % (i + 1))
            continue
        at = "game %d (%r)" % (i + 1, g.get("title"))
        bad = []                                        # (its fields of the wrong type: not looked into further)
        for k, t in list(FIELDS.items()) + list(OPTIONAL.items()):
            if k not in g:
                if k in FIELDS:
                    out.append("%s: no %s" % (at, k))
                    bad.append(k)
            elif not isinstance(g[k], t) or (isinstance(g[k], bool) and t is not bool):   # (true is not a number)
                out.append("%s: %s is %r" % (at, k, g[k]))
                bad.append(k)
        out += ["%s: %s is not a field" % (at, k) for k in g if k not in FIELDS and k not in OPTIONAL]
        if "status" not in bad and g["status"] not in STATUS:
            out.append("%s: status %r is none of %s" % (at, g["status"], ", ".join(STATUS)))
        for k in ("graphics", "audio", "save"):
            if k not in bad and g[k] not in PART:
                out.append("%s: %s %r is none of ok, minor, bad, null" % (at, k, g[k]))
        for k in ("fps_average", "fps_1_percent_low"):
            if k not in bad and g[k] is not None and not (0 <= g[k] <= 1000):
                out.append("%s: %s %r is not a frame rate" % (at, k, g[k]))
        if "issues" not in bad and not all(isinstance(x, str) for x in g["issues"]):
            out.append(at + ": issues are not all text")
        if "issues_uk" in g and "issues_uk" not in bad and "issues" not in bad and (
                len(g["issues_uk"]) != len(g["issues"]) or not all(isinstance(x, str) for x in g["issues_uk"])):
            out.append(at + ": issues_uk is not the issues in Ukrainian, one for one")
        blank = lambda v: isinstance(v, str) and not v.strip()
        if any(blank(x) for k in ("issues", "issues_uk") if k not in bad and isinstance(g.get(k), list) for x in g[k]) \
                or blank(g.get("last_known")) or blank(g.get("last_known_uk")):
            out.append(at + ": an empty issue or note")
        if bool(g.get("last_known")) != bool(g.get("last_known_uk")):
            out.append(at + ": last_known and last_known_uk go together")
        if ("save_note" in g) != ("save_note_uk" in g) or blank(g.get("save_note")) or blank(g.get("save_note_uk")):
            out.append(at + ": save_note and save_note_uk go together, and say something")
        if g.get("issues") and "issues_uk" not in g:
            out.append(at + ": issues with no issues_uk (both pages show them)")
        if g.get("status") != "untested" and not (g.get("build") and g.get("tested_at")):
            out.append(at + ": a status other than untested needs the build and the date it was seen with")
        if g.get("status") != "untested" and not {"how", "depth", "minutes", "status"} & set(bad):
            if g.get("how") not in HOW:
                out.append("%s: how %r is none of %s" % (at, g.get("how"), ", ".join(HOW)))
            if g.get("depth") is not None and g["depth"] not in DEPTH:
                out.append("%s: depth %r is none of %s, null (not known)" % (at, g["depth"], ", ".join(DEPTH)))
            elif g.get("status") in LEAST and g.get("depth") not in LEAST[g["status"]] and not (g.get("how") == "manual" and g.get("depth") is None):
                out.append("%s: %s, and only %s of it was seen" % (at, g["status"], g.get("depth") or "an unknown part"))
            if g.get("minutes") is not None and not 0 < g["minutes"] < 100000:
                out.append("%s: %r minutes" % (at, g["minutes"]))
            if g.get("how") == "automatic" and g.get("minutes") is None and g["status"] != "crashes":   # (a hang leaves no log)
                out.append(at + ": an automatic run, and not how long")
        if "game_code" not in bad and "revision" not in bad:
            key = (g["game_code"], g["revision"])
            if key in codes:
                out.append("%s: %s rev %s is there twice" % (at, *key))
            codes.add(key)
    return out


def cell(v):
    """Text for a table cell: no pipe or line break of its own to split the row."""
    return " ".join(str(v).split()).replace("|", "\\|")


def fps(g):
    if g["fps_average"] is None:
        return "—"
    v = "%g" % g["fps_average"]
    return v + (" (1%% low %g)" % g["fps_1_percent_low"] if g["fps_1_percent_low"] is not None else "")


def seen(g, en):
    """How much was seen, how long, and by whom."""
    if g["status"] == "untested":
        return "—"
    k = 0 if en else 1
    said = [DEPTH[g["depth"]][k] if g.get("depth") else ("how much is not known" if en else "скільки, невідомо")]
    if g.get("minutes"):
        said.append(("%g min" if en else "%s хв") % (g["minutes"] if en else ("%g" % g["minutes"]).replace(".", ",")))
    return ", ".join(said + [HOW[g["how"]][k]])


def page(games, lang):
    en = lang == "en"
    order = list(STATUS)
    games = sorted(games, key=lambda g: (order.index(g["status"]), g["title"].lower()))
    count = {s: sum(g["status"] == s for g in games) for s in STATUS}
    L = []
    if en:
        L += ["# Compatibility", "",
              "What each game was seen to do on a Switch, with the build it was played with. Made by `tools/compat.py` "
              "from [compat/games.json](compat/games.json): edit that, not this page. "
              "[Українською](COMPATIBILITY.uk.md).", "",
              "Only the games listed here were tested; nothing is said of the rest of the DS library. A new build "
              "makes a game *untested* until it is played again.", "",
              "The status says how what was seen of a game went; **Seen** says how much that was, and whether somebody played or "
              "a recorded run was played by itself, its pictures looked through afterwards. Such a run of a few minutes is no "
              "test of the whole game, and does not hear the sound nor load a save unless it says so.", ""]
    else:
        L += ["# Сумісність", "",
              "Як кожна гра поводилася на Switch і з якою збіркою її перевіряли. Сторінку створює `tools/compat.py` "
              "з [compat/games.json](compat/games.json): змінюйте JSON, а не цю сторінку. [English](COMPATIBILITY.md).", "",
              "Перевірено лише ігри з цього списку; про решту бібліотеки DS тут нічого не стверджується. Після нової "
              "збірки гра стає *неперевіреною*, доки її не зіграють знову.", "",
              "Статус каже, як пройшло те, що перевірено. **Перевірено** каже, скільки саме гри побачено і чи грала людина, чи "
              "це записаний прогін, який консоль відтворила сама, а знімки екрана переглянуто потім. Кілька хвилин такого "
              "прогону не є перевіркою всієї гри: звук і завантаження збережень він не перевіряє, якщо не сказано інакше.", ""]
    L.append(" · ".join("%s %s: %d" % (STATUS[s][0], STATUS[s][1 if en else 2], count[s]) for s in STATUS if count[s]))
    L.append("")
    head = (["Game", "Code", "Status", "Seen", "FPS", "Graphics", "Audio", "Saves", "Resolution", "Build", "Date"] if en else
            ["Гра", "Код", "Статус", "Перевірено", "FPS", "Графіка", "Звук", "Збереження", "Роздільна здатність", "Збірка", "Дата"])
    L += ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    for g in games:
        st = STATUS[g["status"]]
        res = (g["resolution"] or "—") + (" OC" if g["overclock"] else "")
        note = g.get("save_note" if en else "save_note_uk")
        saves = PART[g["save"]] + (" " + cell(note) if note else "")
        L.append("| %s | %s %s%s | %s %s | %s | %s | %s | %s | %s | %s | %s | %s |" % (
            cell(g["title"]), cell(g["game_code"]), cell(g["region"]), " rev %d" % g["revision"] if g["revision"] else "",
            st[0], st[1 if en else 2], seen(g, en), fps(g), PART[g["graphics"]], PART[g["audio"]], saves, cell(res),
            "`%s`" % cell(g["build"]) if g["build"] else "—", cell(g["tested_at"] or "—")))
    noted = [g for g in games if g["issues"] or g.get("last_known")]
    if noted:
        L += ["", "## Known issues" if en else "## Відомі проблеми", ""]
        for g in noted:
            L.append("**%s**" % g["title"])
            L += ["- " + x for x in (g["issues"] if en else g.get("issues_uk", []))]
            if g.get("last_known"):
                L.append(("- Seen with an earlier build: " + g["last_known"]) if en else
                         ("- З попередньою збіркою: " + g["last_known_uk"]))
            L.append("")
    L += ["", "## Statuses" if en else "## Статуси", ""]
    L += ["- %s **%s**: %s" % (v[0], v[1 if en else 2], v[3 if en else 4]) for v in STATUS.values()]
    L += ["", ("Graphics, audio, saves: ✅ fine, ⚠️ small faults, ❌ broken, — not checked; the words beside it say how the game was got past a fault of its saves. Resolution: the one it was "
               "played at (OC: CPU overclocked); in brackets, the scale the log shows (lowered by the runtime when the "
               "GPU is late).") if en else
          ("Графіка, звук, збереження: ✅ гаразд, ⚠️ дрібні вади, ❌ не працює, — не перевірено; слова поруч кажуть, як обійшли ваду збережень. Роздільна здатність: та, "
           "з якою грали (OC: розгін CPU); у дужках — масштаб за логом (рантайм знижує його, коли GPU не встигає)."), ""]
    return "\n".join(L)


def header(path):
    """(title, code, region, revision) from a cartridge's header and the English title of its banner."""
    with open(path, "rb") as f:
        h = f.read(0x200)
        if len(h) < 0x200:
            raise SystemExit("%s: not a DS cartridge (%d bytes)" % (path, len(h)))
        code = h[12:16].decode("ascii", "replace")
        rev = h[0x1E]
        title = h[:12].decode("ascii", "replace").rstrip("\0").title()
        (banner,) = struct.unpack_from("<I", h, 0x68)
        if banner:
            f.seek(banner + 0x340)                       # the English title: UTF-16, lines split by newlines
            t = f.read(0x100).decode("utf-16-le", "replace").split("\0")[0]
            lines = [x.strip() for x in t.splitlines() if x.strip()]
            if lines:
                title = lines[0] if len(lines) < 3 else " ".join(lines[:-1])   # (the last line: the publisher)
    return title, code, REGION.get(code[3:], code[3:]), rev


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--check", action="store_true")
    p.add_argument("--add", nargs="+", metavar="ROM")
    a = p.parse_args(argv)
    games = load() if os.path.exists(DB) else []
    if a.add and a.check:
        p.error("--add changes the list; --check only reads it")
    if a.add:
        bad = problems(games)
        if bad:                                         # (nothing added to a list that is wrong already)
            print("\n".join(bad), file=sys.stderr)
            return 1
        have = {(g["game_code"], g["revision"]) for g in games}
        for rom in a.add:
            title, code, region, rev = header(rom)
            if (code, rev) in have:
                continue
            games.append({"name": os.path.splitext(os.path.basename(rom))[0], "title": title, "game_code": code,
                          "region": region, "revision": rev, "build": None, "tested_at": None, "status": "untested",
                          "fps_average": None, "fps_1_percent_low": None, "resolution": None, "overclock": False,
                          "graphics": None, "audio": None, "save": None, "issues": [], "depth": None, "how": None, "minutes": None})
            have.add((code, rev))
            print("added %s (%s)" % (title.encode("ascii", "replace").decode(), code))
        games.sort(key=lambda g: g["title"].lower())
        data = (json.dumps(games, ensure_ascii=False, indent=2) + "\n").encode("utf-8")   # (all of it, before any write)
        os.makedirs(os.path.dirname(DB), exist_ok=True)
        with open(DB + ".new", "wb") as f:
            f.write(data)
        os.replace(DB + ".new", DB)
    bad = problems(games)
    if bad:
        print("\n".join(bad), file=sys.stderr)
        return 1
    stale = []
    for lang, path in PAGES.items():
        text = page(games, lang).encode("utf-8")
        old = open(path, "rb").read().replace(b"\r\n", b"\n") if os.path.exists(path) else None   # (a Windows checkout)
        if old == text:
            continue
        if a.check:
            stale.append(path)
        else:
            with open(path, "wb") as f:
                f.write(text)
            print("wrote " + os.path.relpath(path, ROOT))
    if stale:
        print("not as compat/games.json makes it (run tools/compat.py): " + ", ".join(stale), file=sys.stderr)
        return 1
    if a.check:
        print("cases: %d run, 0 failed (games of the list)\n%d games, pages up to date" % (len(games), len(games)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
