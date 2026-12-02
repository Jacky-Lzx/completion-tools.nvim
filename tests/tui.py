"""Exercise a real terminal without a Python Neovim or terminal dependency."""
import fcntl
import json
import os
from pathlib import Path
import pty
import re
import select
import shutil
import signal
import struct
import subprocess
import tempfile
import termios
import time

root = Path(__file__).resolve().parent.parent
with tempfile.TemporaryDirectory(prefix="completion-tools-tui-") as temporary:
    state = Path(temporary) / "state.json"
    env = dict(os.environ, TERM="xterm-256color", COMPLETION_TUI_STATE=str(state),
               XDG_CONFIG_HOME=temporary + "/config",
               XDG_STATE_HOME=temporary + "/state", XDG_CACHE_HOME=temporary + "/cache",
               NVIM_LOG_FILE=temporary + "/nvim.log")
    primary, secondary = pty.openpty()
    fcntl.ioctl(secondary, termios.TIOCSWINSZ, struct.pack("HHHH", 36, 120, 0, 0))
    child = subprocess.Popen([os.environ.get("NVIM", shutil.which("nvim")), "-u", "tests/tui_init.lua",
                              "-i", "NONE", "-n"], cwd=root, env=env,
                             stdin=secondary, stdout=secondary, stderr=secondary, start_new_session=True)
    os.close(secondary)
    output = bytearray()

    def wait(predicate, description):
        deadline = time.monotonic() + 4
        latest = None
        while time.monotonic() < deadline:
            if select.select([primary], [], [], 0.01)[0]:
                try:
                    output.extend(os.read(primary, 65536))
                except OSError:
                    break
            try:
                latest = json.loads(state.read_text())
            except (FileNotFoundError, json.JSONDecodeError):
                continue
            if predicate(latest):
                return latest
        raise AssertionError(f"{description}: {latest}, child exit={child.poll()}, terminal tail={output[-1600:]!r}")

    try:
        wait(lambda s: s["mode"] == "n", "startup")
        os.write(primary, b"i")
        wait(lambda s: s["mode"] == "i", "enter insert")
        idle_until = time.monotonic() + 0.1
        while time.monotonic() < idle_until:
            snapshot = wait(lambda s: s["mode"] == "i", "idle insert")
            assert not snapshot["visible"], "Idle insert opened a menu"
        os.write(primary, b"al")
        snapshot = wait(lambda s: s["visible"] and s.get("selected") == "alpha" and s.get("prefix") == "al"
                        and "Buffer" in s.get("menu_screen", "") and "Text" in s.get("menu_screen", ""),
                        "terminal menu")
        assert snapshot["menu"]["row"] + snapshot["menu"]["height"] + 1 < snapshot["input_row"], snapshot
        assert snapshot["menu"]["cursor"] == snapshot["menu"]["height"], snapshot
        assert "alpha" in snapshot["menu_rows"][-1] and "alphanumeric" in snapshot["menu_rows"][0], snapshot
        wait(lambda s: s.get("screen_word") == "al", "input row remains visible above the terminal menu")
        attrs = snapshot["menu_attrs"]
        assert "Text" in snapshot["menu_screen"] and "Buffer" in snapshot["menu_screen"], snapshot
        assert attrs["alpha"] != attrs["pha"] == attrs["Text"], snapshot
        assert b"38;2;160;160;160" in output, "Text candidates must use gray"
        os.write(primary, b"\x10")
        moved = wait(lambda s: s.get("selected") == "alphabet", "Ctrl-P moves up in the reversed menu")
        assert moved["menu"]["cursor"] == snapshot["menu"]["cursor"] - 1, moved
        os.write(primary, b"\t!")
        wait(lambda s: s["line"] == "alphabet!" and s["mode"] == "i", "accept and continue typing")
        os.write(primary, b"\x1b")
        wait(lambda s: not s["visible"] and s["mode"] == "n", "Escape cleanup")
        # Match highlighting can split the label across terminal escape sequences.
        assert "alpha" in snapshot["menu_screen"], "Menu text was not rendered to the terminal"
        os.write(primary, b":lua completion_tui_triggers()\r")
        wait(lambda s: s["mode"] == "n" and s["line"] == "", "symbol trigger fixture")
        os.write(primary, b"ia")
        wait(lambda s: s["visible"], "word completion before punctuation")
        for char in (" ", "(", ")", "[", "]", "{", "}", ",", ";", ":", "/", "\\", "，", "。"):
            os.write(primary, char.encode())
            wait(lambda s: s["line"] == "a" + char and not s["visible"], "symbol closes terminal menu")
            # Wait beyond a frame to catch a delayed automatic reopen.
            until = time.monotonic() + 0.06
            while time.monotonic() < until:
                snapshot = wait(lambda s: s["line"] == "a" + char, "blocked symbol remains inserted")
                assert not snapshot["visible"], snapshot
            os.write(primary, b"\x7f")
            wait(lambda s: s["line"] == "a" and s["visible"], "backspace restores word completion")
        os.write(primary, b".")
        wait(lambda s: s["line"] == "a." and s["visible"], "dot opens terminal menu")
        os.write(primary, b"(")
        wait(lambda s: s["line"] == "a.(" and not s["visible"], "bracket closes dot completion")
        os.write(primary, b"\x00")
        wait(lambda s: s["line"] == "a.(" and s["visible"], "manual completion after a blocked symbol")
        os.write(primary, b"\x1b:lua vim.bo.filetype='tex'\rA{")
        wait(lambda s: s["line"] == "a.({" and s["visible"], "filetype-specific brace trigger")
        os.write(primary, b" \x1b")
        wait(lambda s: s["mode"] == "n" and not s["visible"], "symbol trigger cleanup")
        os.write(primary, b":lua completion_tui_flicker()\r")
        wait(lambda s: s["mode"] == "n" and s["line"] == "", "flicker fixture")
        os.write(primary, b"ia")
        snapshot = wait(lambda s: s.get("flicker") and s["flicker"]["samples"] > 0, "initial ready frame")
        window = snapshot["menu"]["win"]
        prefix = "a"
        for char in "bcdef":
            prefix += char
            os.write(primary, char.encode())
            snapshot = wait(lambda s: s.get("prefix") == prefix and not s["can_accept"], "pending replacement")
            assert snapshot["visible"] and snapshot["menu"]["win"] == window, snapshot
        wait(lambda s: s["can_accept"], "latest ready result")
        os.write(primary, b"\x7f")
        snapshot = wait(lambda s: s.get("prefix") == "abcde" and not s["can_accept"], "pending backspace")
        snapshot = wait(lambda s: s["can_accept"], "ready after backspace")
        stats = snapshot["flicker"]
        assert stats["samples"] >= 6 and stats["hidden"] == stats["blank"] == stats["closed"] == 0, snapshot
        os.write(primary, b"\x1b")
        wait(lambda s: s["mode"] == "n" and not s["visible"], "flicker fixture cleanup")
        for row in (1, 32):
            os.write(primary, f":lua completion_tui_handoff({row})\r".encode())
            wait(lambda s: s["mode"] == "n" and s["line"] == "", "content handoff fixture")
            os.write(primary, b"ia")
            wait(lambda s: s.get("handoff", {}).get("samples", 0) > 0,
                 "slow provider initially visible")
            for key, expected in ((b"l", "al"), (b"p", "alp"), (b"h", "alph"),
                                  (b"\x7f", "alp"), (b"h", "alph")):
                os.write(primary, key)
                snapshot = wait(lambda s: s.get("prefix") == expected and not s["can_accept"]
                                and expected + "Fast" in s.get("menu_all_screen", ""),
                                "fresh fast result retains the slow candidate")
                until = time.monotonic() + 0.025
                while time.monotonic() < until:
                    snapshot = wait(lambda s: s.get("prefix") == expected, "handoff frames")
                    assert snapshot["handoff"]["missing"] == snapshot["handoff"]["moved"] == 0, snapshot
            snapshot = wait(lambda s: s["can_accept"], "fresh slow result replaces retained candidate")
            assert snapshot["handoff"]["samples"] >= 10, snapshot
            assert snapshot["handoff"]["missing"] == snapshot["handoff"]["moved"] == 0, snapshot
            os.write(primary, b"\t!\x1b")
            wait(lambda s: s["line"] == "alphabetSlow!" and s["mode"] == "n" and not s["visible"],
                 "accept latest source result")
        os.write(primary, b":lua completion_tui_height()\r")
        wait(lambda s: s["mode"] == "n" and s["line"] == "", "height fixture")
        os.write(primary, b"ia")
        snapshot = wait(lambda s: s.get("prefix") == "a" and s.get("menu", {}).get("height") == 12,
                        "initial tall menu")
        window = snapshot["menu"]["win"]
        assert snapshot["menu"]["row"] < snapshot["input_row"], snapshot
        width, source_col = snapshot["menu"]["width"], snapshot["menu_source_col"]
        prefix = "a"
        steps = []
        for char in b"bcdefgh":
            prefix += chr(char)
            steps.append((bytes([char]), prefix))
        steps.extend([(b"\x7f", "abcdefg"), (b"h", "abcdefgh")])
        for key, expected in steps:
            os.write(primary, key)
            snapshot = wait(lambda s: s.get("prefix") == expected and s["can_accept"]
                            and expected + "Fast" in s.get("menu_screen", ""), "fresh contents while typing")
            deadline = time.monotonic() + 0.045
            while time.monotonic() < deadline:
                snapshot = wait(lambda s: s.get("prefix") == expected, "continuous height sampling")
                assert snapshot["menu"]["win"] == window and snapshot["menu"]["height"] == 12, snapshot
                assert snapshot["menu"]["width"] == width and snapshot["menu_source_col"] == source_col, snapshot
                assert snapshot["menu"]["row"] < snapshot["input_row"], snapshot
                if expected + "Slow" not in "".join(snapshot["menu_rows"]):
                    assert all(row == "" for row in snapshot["menu_rows"][:-2]), snapshot
                    assert not snapshot["menu_blank_screen"].strip(), snapshot
        snapshot = wait(lambda s: s.get("menu", {}).get("height") == 2, "height shrinks after quiet input")
        assert snapshot["menu"]["win"] == window and snapshot["menu"]["row"] < snapshot["input_row"], snapshot
        assert snapshot["menu"]["width"] == width and snapshot["menu_source_col"] == source_col, snapshot
        os.write(primary, b"\x0e\t!\x1b")
        wait(lambda s: s["mode"] == "n" and s["line"] == "abcdefghFast2!" and not s["visible"],
             "accept current candidate after delayed shrink")
        os.write(primary, b":lua completion_tui_selection()\r")
        wait(lambda s: s["mode"] == "n" and s["line"] == "", "selection fixture")
        os.write(primary, b"ial")
        snapshot = wait(lambda s: s.get("selected") == "alpha", "fast automatic selection")
        window = snapshot["menu"]["win"]
        snapshot = wait(lambda s: s.get("first") == "alphaLsp" and s.get("selected") == "alphaLsp",
                        "automatic selection follows slow-source ranking")
        assert snapshot["menu"]["win"] == window, snapshot
        os.write(primary, b"\t!\x1b")
        wait(lambda s: s["mode"] == "n" and s["line"] == "alphaLsp!", "accept latest first candidate")
        os.write(primary, b":lua completion_tui_selection()\r")
        wait(lambda s: s["mode"] == "n" and s["line"] == "", "manual selection fixture")
        os.write(primary, b"ial")
        wait(lambda s: s.get("selected") == "alpha", "fast ready candidate")
        os.write(primary, b"\x0e")
        wait(lambda s: s.get("selected") == "alphaZ", "explicit candidate navigation")
        wait(lambda s: s.get("first") == "alphaLsp" and s.get("selected") == "alphaZ",
             "manual selection survives slow-source ranking")
        os.write(primary, b"p")
        wait(lambda s: s.get("prefix") == "alp" and not s["can_accept"] and s.get("selected") == "alphaLsp",
             "typing resets selection while retaining the slow source")
        wait(lambda s: s["can_accept"] and s.get("first") == "alphaLsp" and s.get("selected") == "alphaLsp",
             "new query receives a fresh slow-source result")
        os.write(primary, b"\x1b")
        wait(lambda s: s["mode"] == "n" and not s["visible"], "selection fixture cleanup")
        os.write(primary, b":lua completion_tui_paging()\r")
        wait(lambda s: s["mode"] == "n" and s["line"] == "" and s.get("paging_calls") == 0,
             "paging fixture")
        calls = 0
        for trigger, stem in ((b"ial", "alpha"), (b":CompletionPaging", "CompletionPaging")):
            os.write(primary, trigger)
            wait(lambda s: s.get("selected") == stem + "01", "initial paging candidate")
            steps = (((b"\x1bd", 1), (b"\x1bu", 6), (b"\x1bu", 8), (b"\x1bu", 8),
                      (b"\x1bd", 3), (b"\x1bd", 1), (b"\x1bd", 1))
                     if trigger.startswith(b":") else
                     ((b"\x1bd", 6), (b"\x1bd", 8), (b"\x1bd", 8),
                      (b"\x1bu", 3), (b"\x1bu", 1), (b"\x1bu", 1)))
            for key, index in steps:
                os.write(primary, key)
                calls += 1
                wait(lambda s: s.get("paging_calls") == calls and s.get("selected") == f"{stem}{index:02d}",
                     "Alt paging stops at list boundaries")
            os.write(primary, b"\x1b")
            wait(lambda s: s["mode"] == "n" and not s["visible"], "paging cleanup")
        os.write(primary, b":lua completion_tui_semantic()\r")
        wait(lambda s: s["line"] == "" and s["mode"] == "n", "semantic fixture")
        os.write(primary, b"ide")
        snapshot = wait(lambda s: s["visible"] and "decode(value: string): number" in s.get("menu_screen", ""),
                        "semantic terminal menu")
        assert "Function" in snapshot["menu_screen"], snapshot
        attrs = snapshot["menu_attrs"]
        assert attrs["decode"] != attrs["code"] != attrs["string"], snapshot
        rgb_colors = (b"38;2;239;69;69", b"38;2;52;211;153", b"48;2;18;52;86")
        wait(lambda s: all(rgb in output for rgb in rgb_colors), "terminal RGB highlights flushed")
        os.write(primary, b"\t!\x1b")
        wait(lambda s: s["line"] == "decode(!)" and s["mode"] == "n" and not s["visible"],
             "display-only signature acceptance")
        os.write(primary, b":lua completion_tui_prose()\r")
        wait(lambda s: s["line"] == "" and s["mode"] == "n", "prose fixture")
        os.write(primary, b"iwi")
        snapshot = wait(lambda s: s["visible"] and "Requested PDF high-resolution width" in s.get("menu_screen", ""),
                        "prose detail terminal menu")
        attrs = snapshot["menu_attrs"]
        assert len({attrs[word] for word in ("Requested", "PDF", "high", "-", "resolution")}) == 1, snapshot
        os.write(primary, b"\t\x1b")
        wait(lambda s: s["line"] == "width()" and s["mode"] == "n" and not s["visible"],
             "prose detail does not change accepted text")
        os.write(primary, b":lua completion_tui_snippet()\r")
        wait(lambda s: s["line"] == "" and s["mode"] == "n", "snippet fixture")
        os.write(primary, b"iign")
        snapshot = wait(lambda s: s["visible"] and "\\input" in s.get("doc_screen", ""),
                        "snippet menu and code documentation")
        assert "Snippet" in snapshot["menu_screen"], snapshot
        attrs = snapshot["menu_attrs"]
        assert attrs["ignore"] != attrs["ore"] == attrs["Snippet"], snapshot
        assert "`" not in snapshot["doc_screen"] and "Use path." in snapshot["doc_screen"], snapshot
        assert "*" not in snapshot["doc_screen"] and "---" in snapshot["doc_lines"], snapshot
        assert any(re.fullmatch("─{3,}", row) for row in snapshot["doc_screen"].splitlines()), snapshot
        assert "@param path" in snapshot["doc_screen"], snapshot
        assert any(b"3" in codes.split(b";") for codes in re.findall(rb"\x1b\[([0-9;]*)m", output)), \
            "Markdown italics were not emitted to the terminal"
        for rgb in (b"38;2;198;120;221", b"38;2;86;182;194"):
            assert rgb in output, f"Missing snippet/documentation RGB highlight {rgb!r}"
        os.write(primary, b"\t!\x1b")
        wait(lambda s: s["line"] == "ignore!" and s["mode"] == "n" and not s["visible"],
             "snippet candidate acceptance")
        os.write(primary, b":lua completion_tui_files()\r")
        wait(lambda s: s["line"] == "" and s["mode"] == "n", "file fixture")
        os.write(primary, b"iTe")
        path = "/Users/test/Research/Papers/Very_Long_Project/TeX/0_Abstract.tex"
        snapshot = wait(lambda s: s.get("doc_lines") == [path]
                        and "0_Abstract.tex" in s.get("menu_screen", "")
                        and path in s.get("doc_screen", "").replace("\n", "").replace(" ", ""),
                        "file path detail painted on screen")
        assert "TeX/4_Experimental_Results.tex" in snapshot["menu_rows"][1], snapshot
        assert "…" in snapshot["menu_screen"], snapshot
        attrs = snapshot["menu_attrs"]
        assert attrs["Abstract"] == attrs[".tex"], snapshot
        assert snapshot["menu_source_attrs"][0] != attrs["Abstract"], snapshot
        assert path in snapshot["doc_screen"].replace("\n", "").replace(" ", ""), snapshot
        os.write(primary, b"\x0e")
        path = "/Users/test/Research/Papers/Very_Long_Project/TeX/4_Experimental_Results.tex"
        wait(lambda s: s.get("selected") == "TeX/4_Experimental_Results.tex"
             and s.get("doc_lines") == [path], "labelDetails metadata remains complete after selection")
        fcntl.ioctl(primary, termios.TIOCSWINSZ, struct.pack("HHHH", 36, 90, 0, 0))
        child.send_signal(signal.SIGWINCH)
        # Resizing intentionally dismisses completion; reopen at the new width.
        wait(lambda s: s.get("columns") == 90 and not s["visible"], "terminal resized")
        os.write(primary, b"\x00")
        wait(lambda s: s.get("selected") == "TeX/0_Abstract.tex", "reopen after resize")
        os.write(primary, b"\x0e")
        wait(lambda s: s.get("columns") == 90 and s.get("doc_lines") == [path]
             and "Results.tex" in s.get("menu_rows", [""])[1],
             "narrow terminal keeps the distinguishing path suffix")
        os.write(primary, b"\t!\x1b")
        wait(lambda s: s["line"] == "TeX/4_Experimental_Results.tex!" and s["mode"] == "n",
             "file metadata does not enter accepted text")
        fcntl.ioctl(primary, termios.TIOCSWINSZ, struct.pack("HHHH", 36, 120, 0, 0))
        child.send_signal(signal.SIGWINCH)
        os.write(primary, b":lua completion_tui_path_preview()\r")
        wait(lambda s: s.get("columns") == 120 and s["line"] == "" and s["mode"] == "n",
             "path preview fixture and restored terminal width")
        os.write(primary, b"i./")
        snapshot = wait(lambda s: s.get("selected") == "previewa.lua"
                        and "preview value" in s.get("doc_screen", ""),
                        "slash opens a file preview in the terminal documentation window")
        assert "**literal** `code`" in snapshot["doc_screen"], snapshot
        assert snapshot["line"] == "./" and snapshot["mode"] == "i", snapshot
        os.write(primary, b"previewb")
        wait(lambda s: s.get("selected") == "previewb.lua"
             and "other preview" in s.get("doc_screen", ""), "burst input replaces the file preview")
        os.write(primary, b"\t!\x1b")
        wait(lambda s: s["line"] == "./previewb.lua!" and s["mode"] == "n"
             and not s.get("doc_win"), "accepting a preview inserts only the filename and closes documentation")
        os.write(primary, b":lua completion_tui_directories()\r")
        wait(lambda s: s["line"] == "" and s["mode"] == "n", "directory continuation fixture")
        os.write(primary, b"i./ou")
        wait(lambda s: s.get("selected") == "outer/" and s["can_accept"]
             and "nested/" in s.get("doc_screen", ""), "outer directory previews its immediate children")
        os.write(primary, b"\t")
        wait(lambda s: s["line"] == "./outer/" and s.get("selected") == "nested/"
             and "nested/" in s.get("menu_screen", "") and s["can_accept"]
             and "file.txt" in s.get("doc_screen", ""),
             "directory acceptance paints its children and their preview without a slash trigger")
        os.write(primary, b"\t")
        wait(lambda s: s["line"] == "./outer/nested/" and s.get("selected") == "file.txt"
             and "Directory continuation preview" in s.get("doc_screen", "") and s["can_accept"],
             "nested directory acceptance paints file candidates and their preview")
        os.write(primary, b"\t")
        wait(lambda s: s["line"] == "./outer/nested/file.txt" and not s["visible"]
             and not s.get("doc_win") and s["mode"] == "i", "file acceptance closes the continuation")
        os.write(primary, b"\x1b")
        wait(lambda s: s["mode"] == "n", "leave directory continuation fixture")
        os.write(primary, b":lua completion_tui_dictionary()\r")
        wait(lambda s: s["line"] == "" and s["mode"] == "n", "dictionary fixture")
        os.write(primary, b"iAPP")
        wait(lambda s: s.get("selected") == "APPLE" and "Meaning of apple." in s.get("doc_screen", ""),
             "dictionary meaning rendered in the terminal")
        os.write(primary, b"\t!\x1b")
        wait(lambda s: s["line"] == "APPLE!" and s["mode"] == "n" and not s["visible"],
             "dictionary meaning is display-only")
        os.write(primary, b":lua completion_tui_cmdline()\r")
        wait(lambda s: s["mode"] == "n", "command-line setup")
        os.write(primary, b":help CompletionTui")
        snapshot = wait(lambda s: s.get("selected") == "CompletionTui-local-Help"
                        and "CompletionTui-local-Help" in s.get("menu_screen", "")
                        and s.get("menu_attrs", {}).get("local", 0) != 0,
                        "literal help tag colors in the terminal")
        attrs = snapshot["menu_attrs"]
        assert attrs["local"] == attrs["-"] == attrs["Help"] == attrs["Reference"], snapshot
        assert attrs["CompletionTui"] != attrs["local"], snapshot
        os.write(primary, b"\x1b")
        wait(lambda s: s["mode"] == "n" and not s["visible"], "help completion cleanup")
        os.write(primary, b":")
        snapshot = wait(lambda s: s["mode"] == "c" and s["cmdline"] == "", "idle command line")
        assert not snapshot["visible"], snapshot
        os.write(primary, b"CmTui")
        snapshot = wait(lambda s: s["visible"] and s.get("selected") == "CompletionTuiAlpha",
                        "fuzzy terminal command menu")
        assert snapshot["wildoptions"] == "tagfile", snapshot
        assert snapshot["menu"]["row"] + snapshot["menu"]["height"] + 1 < snapshot["input_row"], snapshot
        os.write(primary, b"\x0e")
        snapshot = wait(lambda s: s.get("selected") == "CompletionTuiAlpine", "command selection")
        assert snapshot["cmdline"] == "CmTui", snapshot
        os.write(primary, b"\t")
        snapshot = wait(lambda s: s["cmdline"] == "CompletionTuiAlpine"
                        and "CompletionTuiAlpine" in s.get("cmdline_screen", ""),
                        "accepted command is immediately visible")
        assert snapshot["mode"] == "c" and not snapshot.get("executed"), snapshot
        assert snapshot["wildoptions"] == "tagfile", snapshot
        os.write(primary, b"\r")
        wait(lambda s: s["mode"] == "n" and s.get("executed") == "alpine" and not s["visible"],
             "native Enter executes accepted command")
        os.write(primary, b":lua completion_tui_copilot()\r")
        wait(lambda s: s["mode"] == "n" and s.get("copilot", {}).get("requests") == 0,
             "Copilot fixture")
        os.write(primary, b"ipr")
        wait(lambda s: s.get("copilot", {}).get("requests") == 1, "initial Copilot request")
        os.write(primary, b"i")
        snapshot = wait(lambda s: s.get("selected") == 'print("fresh")'
                        and "Copilot" in s.get("menu_screen", "")
                        and s.get("copilot", {}).get("cancelled") == 1,
                        "latest Copilot suggestion after cancelling old request")
        rows = [row for row in snapshot["menu_rows"] if "Copilot" in row]
        assert len(rows) == 3 and all("print_more" not in row for row in rows), snapshot
        assert len(snapshot["copilot_marks"]) == 3 and all(
            count == 4 for count in snapshot["copilot_marks"].values()), snapshot
        wait(lambda s: b"38;2;165;102;221" in output, "theme-derived Copilot RGB emitted to terminal")
        os.write(primary, b"\x0e")
        wait(lambda s: s.get("selected") == 'printf("fresh")', "Copilot candidate navigation")
        # The cancelled response deliberately arrives late; it must not replace selection.
        until = time.monotonic() + 0.35
        while time.monotonic() < until:
            snapshot = wait(lambda s: s.get("selected") == 'printf("fresh")', "late Copilot reply ignored")
            assert "stale" not in snapshot.get("menu_screen", ""), snapshot
        window = snapshot["menu"]["win"]
        for text, selected in ((b"nt", 'print("fresh")'), (b"f", 'printf("fresh")'), (b"(", '"fresh")')):
            os.write(primary, text)
            snapshot = wait(lambda s: s["can_accept"] and s.get("selected") == selected
                            and s["line"].endswith(text.decode() + ")"), "cached Copilot continuation")
            assert snapshot["copilot"]["requests"] == 2, snapshot
            assert snapshot["menu"]["win"] == window, snapshot
            assert "stale" not in snapshot.get("menu_screen", ""), snapshot
        until = time.monotonic() + 0.1
        while time.monotonic() < until:
            snapshot = wait(lambda s: s["can_accept"], "cached candidates stay usable after debounce")
            assert snapshot["copilot"]["requests"] == 2, snapshot
        os.write(primary, b"\x0c")
        snapshot = wait(lambda s: s["can_accept"] and s["line"] == '中😀 = printf("fresh)',
                        "accept a Copilot word and keep the remainder")
        assert snapshot["copilot"]["requests"] == 2 and snapshot["menu"]["win"] == window, snapshot
        os.write(primary, b"\x0a")
        snapshot = wait(lambda s: s["can_accept"] and s.get("lines") == ['中😀 = printf("fresh")', ')'],
                        "accept a Copilot line and keep the following line")
        assert snapshot["copilot"]["requests"] == 2 and snapshot["menu"]["win"] == window, snapshot
        os.write(primary, b"\t!\x1b")
        snapshot = wait(lambda s: s["mode"] == "n" and s.get("lines") ==
                        ['中😀 = printf("fresh")', 'print("$1")!'],
                        "Unicode multiline Copilot acceptance and continued typing")
        assert snapshot["copilot"]["accepted"] == ["2:printf"] * 3, snapshot
        assert not snapshot["visible"], snapshot
        os.write(primary, b":lua completion_tui_copilot(true)\r")
        wait(lambda s: s["mode"] == "n" and s.get("copilot", {}).get("requests") == 0, "staged Copilot fixture")
        os.write(primary, b"ipr")
        snapshot = wait(lambda s: s["can_accept"] and s.get("copilot", {}).get("requests") == 2
                        and len([r for r in s.get("menu_rows", []) if "Copilot" in r]) == 1,
                        "staged first candidate is visible while alternatives are pending")
        window = snapshot["menu"]["win"]
        os.write(primary, b"\x0e")
        snapshot = wait(lambda s: len([r for r in s.get("menu_rows", []) if "Copilot" in r]) == 3,
                        "staged alternatives fill the terminal menu")
        assert snapshot["selected"] == 'print("fresh")' and snapshot["menu"]["win"] == window, snapshot
        assert snapshot["copilot"]["requests"] == 2, snapshot
        os.write(primary, b"\t!\x1b")
        snapshot = wait(lambda s: s["mode"] == "n" and s.get("lines") ==
                        ['中😀 = print("fresh")', 'print("$1")!)'], "accept staged first candidate")
        assert snapshot["copilot"]["accepted"] == ["1:print"], snapshot
        os.write(primary, b":lua completion_tui_empty_menu()\r")
        wait(lambda s: s["mode"] == "n" and s.get("empty_menu", {}).get("phase") == "idle",
             "empty-menu fixture")
        os.write(primary, b"ipr")
        snapshot = wait(lambda s: s.get("empty_menu", {}).get("phase") == "pending"
                        and s.get("prefix") == "pr", "Copilot pending without candidates")
        assert not snapshot["visible"], snapshot
        snapshot = wait(lambda s: s.get("empty_menu", {}).get("phase") == "ready" and s["can_accept"]
                        and "print" in s.get("menu_screen", ""), "real candidate paints in terminal")
        snapshot = wait(lambda s: s.get("empty_menu", {}).get("phase") == "empty" and not s["visible"],
                        "final empty result closes terminal menu")
        assert snapshot["empty_menu"]["samples"] >= 5 and snapshot["empty_menu"]["blank"] == 0, snapshot
        os.write(primary, b"\x1b")
        wait(lambda s: s["mode"] == "n" and not s["visible"], "empty-menu cleanup")
        os.write(primary, b":lua completion_tui_source_groups()\r")
        wait(lambda s: s["mode"] == "n" and s["line"] == "", "source group fixture")
        os.write(primary, b"ia")
        initial = wait(lambda s: s.get("selected") == "alpha" and s.get("menu_footer"), "initial group menu")
        os.write(primary, b"\x1bn")
        group = wait(lambda s: s.get("menu_footer", "").startswith(" Words")
                     and "" in s["menu_footer"], "source group and Copilot share the footer")
        assert "…" in group["menu_footer"] and group["menu"]["width"] == initial["menu"]["width"], group
        spun = wait(lambda s: s.get("menu_footer", "").startswith(" Words")
                    and re.search(r"[⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏]", s["menu_footer"])
                    and s["menu_footer"] != group["menu_footer"], "spinner keeps the group label")
        assert spun["menu"]["win"] == group["menu"]["win"], spun
        before_switch = len(output)
        os.write(primary, b"\x1bn")
        wait(lambda s: not s["visible"] and b"Completion sources: Empty" in output[before_switch:],
             "empty group switches with an echo")
        os.write(primary, b"\x1bp")
        wait(lambda s: s.get("menu_footer", "").startswith(" Words"), "previous group restores the menu")
        os.write(primary, b"\x1bp")
        wait(lambda s: s.get("menu_footer") == initial["menu_footer"], "default group clears the footer label")
        os.write(primary, b"l")
        wait(lambda s: s.get("prefix") == "al" and s.get("menu_footer") == initial["menu_footer"],
             "automatic refresh leaves the default group unlabeled")
        os.write(primary, b"\x1b:lua require('completion_tools.source_selection').reset()\r")
        wait(lambda s: s["mode"] == "n" and not s["visible"], "source group cleanup")
        assert output[before_switch:].count(b"Completion sources: Empty") == 1
        for attempt in range(5):
            os.write(primary, b":lua completion_tui_manual()\r")
            wait(lambda s: s["mode"] == "n" and s.get("manual", {}).get("calls") == 0,
                 "manual race fixture")
            # Type the punctuation and manual trigger in one terminal input batch.
            os.write(primary, b"i(\x00")
            snapshot = wait(lambda s: s["visible"] and s.get("selected") == "alpha",
                            "manual completion after blocked symbol")
            snapshot = wait(lambda s: "lua_ls" in s.get("menu_screen", "")
                            and "texlab" in "\n".join(s.get("menu_rows", [])), "LSP client names paint in terminal")
            window = snapshot["menu"]["win"]
            selected = "alpha" if attempt % 2 == 0 else "alpine"
            if selected == "alpine":
                os.write(primary, b"\x0e")
                wait(lambda s: s.get("selected") == selected, "manual selection before LSP attach")
            def manual_refreshed(s):
                assert s["visible"] and s["menu"]["win"] == window, s
                assert s.get("selected") == selected, s
                assert s["manual"]["calls"] <= 2, s
                return s["manual"]["calls"] == 2 and s["can_accept"]

            # Keep checking every sampled frame until the delayed LSP refresh
            # finishes; runner scheduling can exceed a fixed observation window.
            snapshot = wait(manual_refreshed, "manual LSP refresh completes without moving the selection")
            os.write(primary, b"\t!\x1b")
            wait(lambda s: s["mode"] == "n" and s["line"] == "(" + selected + "!" and not s["visible"],
                 "accept refreshed manual candidate and continue typing")
        os.write(primary, b":lua completion_tui_history()\r")
        wait(lambda s: s["mode"] == "n" and s["line"] == "", "history fixture")
        os.write(primary, b"ial")
        wait(lambda s: s.get("selected") == "alpha" and s["can_accept"], "untrained ordering")
        os.write(primary, b"\x0e")
        wait(lambda s: s.get("selected") == "alpine", "select word to learn")
        os.write(primary, b"\t\x1b")
        wait(lambda s: s["mode"] == "n" and s["line"] == "alpine", "learn terminal acceptance")
        os.write(primary, b":lua completion_tui_history()\r")
        wait(lambda s: s["mode"] == "n" and s["line"] == "", "reload persisted history")
        os.write(primary, b"ial")
        wait(lambda s: s.get("selected") == "alpine" and s["can_accept"], "learned ordering after setup")
        os.write(primary, b"\t!\x1b")
        wait(lambda s: s["mode"] == "n" and s["line"] == "alpine!", "accept learned candidate")
        os.write(primary, b":lua completion_tui_fallback()\r")
        wait(lambda s: s["mode"] == "n" and s["line"] == "", "fallback deadline fixture")
        os.write(primary, b"ial")
        wait(lambda s: s.get("selected") == "alpha" and s["can_accept"], "fallback after timeout")
        until = time.monotonic() + 0.3
        while time.monotonic() < until:
            snapshot = wait(lambda s: s["visible"], "sample fallback after stale main reply")
            assert snapshot.get("selected") == "alpha" and len(snapshot["menu_rows"]) == 1, snapshot
        os.write(primary, b"\t!\x1b")
        wait(lambda s: s["mode"] == "n" and s["line"] == "alpha!", "accept capped fallback")
        os.write(primary, b":lua completion_tui_insertion()\r")
        wait(lambda s: s["mode"] == "n" and s["line"] == "    blTAIL", "insert mode snippet fixture")
        os.write(primary, b"i\x00")
        wait(lambda s: s.get("selected") == "block" and s["can_accept"], "insert-range candidate")
        os.write(primary, b"\t")
        wait(lambda s: s["mode"] == "s", "adjusted snippet placeholder selection")
        os.write(primary, b"changed")
        wait(lambda s: s["line"] == "      changed", "replace shifted placeholder")
        os.write(primary, b"\t!\x1b")
        wait(lambda s: s["mode"] == "n" and s.get("lines") ==
             ["    block", "      changed", "    !TAIL"], "snippet final stop preserves suffix and indentation")
        os.write(primary, b":lua completion_tui_diagnostics()\r")
        wait(lambda s: s["mode"] == "n" and s["line"] == "" and "diagnostics" in s, "diagnostic fixture")
        os.write(primary, b"ia")
        wait(lambda s: s.get("diagnostics", {}).get("sources", {}).get("diag", {}).get("status") == "pending",
             "live pending diagnostic")
        wait(lambda s: s["can_accept"] and s["diagnostics"]["sources"]["diag"]["raw_count"] == 2,
             "completed diagnostic counts")
        os.write(primary, b"l")
        snapshot = wait(lambda s: s["can_accept"] and s["diagnostics"]["sources"]["diag"]["cache_hits"] == 1,
                        "live cache diagnostic")
        assert snapshot["diagnostics"]["sources"]["diag"]["requests"] == 1, snapshot
        assert snapshot["diagnostics"]["sources"]["diag"]["shown_count"] == 1, snapshot
        os.write(primary, b"(\x1b")
        wait(lambda s: s["mode"] == "n" and s["diagnostics"]["last_request_reason"] == "trigger_filtered",
             "diagnostic rejection survives leaving Insert mode")
        os.write(primary, b":silent CompletionToolsInfo\r")
        wait(lambda s: s["mode"] == "n", "terminal diagnostic command")
        for cmdtype in (b"/", b"?"):
            os.write(primary, b":lua completion_tui_search()\r")
            wait(lambda s: s["mode"] == "n" and s["line"] == "normalized normalized", "search fixture")
            os.write(primary, cmdtype + b"norm")
            snapshot = wait(lambda s: s["mode"] == "c" and s["cmdline"] == "norm"
                            and not s.get("search_replied", True)
                            and len(set(s.get("search_colors", []))) == 3, "native search highlights before results")
            colors = snapshot["search_colors"]

            def search_painted(s):
                assert s.get("search_colors") == colors, s
                return s["visible"] and "normDeferred" in s.get("menu_screen", "")

            wait(search_painted, "delayed search menu paints without input or lost source highlights")
            until = time.monotonic() + 0.08
            while time.monotonic() < until:
                snapshot = wait(search_painted, "idle search menu retains native highlights")
                assert snapshot["cmdline"] == "norm", snapshot
            os.write(primary, b"\x1b")
            wait(lambda s: s["mode"] == "n" and not s["visible"], "leave search")
        # Reproduce empty cite arguments with >50 snippets and both LSP reply orders.
        for upwards, preferred_first in ((False, False), (True, True)):
            command = f":lua completion_tui_citations({str(upwards).lower()}, {str(preferred_first).lower()})\r"
            os.write(primary, command.encode())
            wait(lambda s: s["mode"] == "n" and s["line"] == "", "citation fixture")
            os.write(primary, b"A\\cite{")
            wait(lambda s: s["visible"] and s.get("citation", {}).get("replies") == 0
                 and len(s["citation"]["sources"]) == 50, "snippet-only citation frame")
            interim = wait(lambda s: s.get("citation", {}).get("replies") == 1
                           and s["citation"]["sources"][0] in ("texquill", "latex_lsp_human"),
                           "first LSP replaces snippets at the top")
            assert interim["citation"]["sources"][0] == ("latex_lsp_human" if preferred_first else "texquill"), interim
            snapshot = wait(lambda s: s.get("citation", {}).get("replies") == 2
                            and s["citation"]["sources"][:2] == ["latex_lsp_human", "texquill"]
                            and "latex_lsp_human" in "\n".join(s.get("menu_rows", [])),
                            "final client order and terminal source labels")
            assert len(snapshot["citation"]["sources"]) == 50, snapshot
            assert all(source == "snippets" for source in snapshot["citation"]["sources"][2:]), snapshot
            rows = snapshot["menu_rows"]
            assert "latex_lsp_human" in rows[-1 if upwards else 0], snapshot
            assert "texquill" in rows[-2 if upwards else 1], snapshot
            assert snapshot["mode"] == "i" and snapshot["line"] == "\\cite{", snapshot
            os.write(primary, b"\t!")
            wait(lambda s: s["mode"] == "i" and s["line"] == "\\cite{Peng18!" and not s["visible"],
                 "preferred citation acceptance and following input")
            os.write(primary, b"\x1b")
            wait(lambda s: s["mode"] == "n" and not s["visible"], "citation cleanup")
        for upwards in (False, True):
            os.write(primary, f":lua completion_tui_pinned_copilot({str(upwards).lower()})\r".encode())
            wait(lambda s: s["mode"] == "n" and s["line"] == "" and s.get("pin", {}).get("phase") == 0,
                 "pinned Copilot fixture")
            os.write(primary, b"Ax")
            wait(lambda s: s["visible"] and len(s.get("pin", {}).get("labels", [])) == 50
                 and s["selected"] == "xLocal01", "ordinary candidates before Copilot arrives")
            forward = b"\x10" if upwards else b"\x0e"
            backward = b"\x0e" if upwards else b"\x10"
            os.write(primary, forward * 3)
            wait(lambda s: s["selected"] == "xLocal04", "manual choice before Copilot arrives")
            interim = wait(lambda s: s.get("pin", {}).get("phase") == 1
                           and s["pin"]["labels"][2] == "xAI1", "first Copilot occupies position three")
            assert interim["selected"] == "xLocal04" and interim["pin"]["labels"][4] == "xLocal04", interim
            snapshot = wait(lambda s: s.get("pin", {}).get("phase") == 2
                            and s["pin"]["labels"][2:5] == ["xAI1", "xAI2", "xAI3"],
                            "Copilot fills positions three through five")
            assert len(snapshot["pin"]["labels"]) == 50 and "xAI4" not in snapshot["pin"]["labels"], snapshot
            assert snapshot["selected"] == "xLocal04" and snapshot["pin"]["labels"][6] == "xLocal04", snapshot
            rows = snapshot["menu_rows"]
            for i in range(3):
                assert f"xAI{i + 1}" in rows[-3 - i if upwards else 2 + i], snapshot
            os.write(primary, backward * 4)
            wait(lambda s: s["selected"] == "xAI1", "navigate to pinned Copilot without inserting")
            os.write(primary, b"\t!")
            wait(lambda s: s["line"] == "xAI1!" and s["mode"] == "i" and not s["visible"],
                 "accept pinned suggestion and continue typing")
            os.write(primary, b"\x1b")
            wait(lambda s: s["mode"] == "n" and not s["visible"], "pinned Copilot cleanup")
        os.write(primary, b":qa!\r")
        deadline = time.monotonic() + 4
        while child.poll() is None and time.monotonic() < deadline:
            if select.select([primary], [], [], 0.02)[0]:
                try:
                    output.extend(os.read(primary, 65536))
                except OSError:
                    break
        if child.poll() is None:
            raise AssertionError(f"quit timed out: {state.read_text()}, terminal tail={output[-1800:]!r}")
        assert child.returncode == 0
        print("tui: stable height, async selection, continuous input, highlights, dictionary, command-line and Copilot multiline acceptance passed")
    finally:
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=2)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
        os.close(primary)
