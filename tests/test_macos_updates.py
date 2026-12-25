"""Finding, checking and swapping in a new version. No test touches the network or an installed app."""
import hashlib
import os
import plistlib
import subprocess
import sys
import time

import pytest

from opendive.platforms.macos import updates as up

mac_only = pytest.mark.skipif(sys.platform != "darwin", reason="needs macOS")
DATA = b"x" * 700_000


def entry(tag, name=up.ASSET, **kw):
    a = {"name": name, "size": len(DATA), "digest": "sha256:" + hashlib.sha256(DATA).hexdigest(),
         "browser_download_url": f"{up.FILES}{tag}/{name}"}
    a.update({k: kw.pop(k) for k in list(kw) if k in a})
    return {"tag_name": tag, "draft": False, "prerelease": False, "body": "hi\n- **a [new](http://x) thing**: `esc`\n- two", "assets": [a], **kw}


def test_only_a_newer_release_with_a_mac_file_is_offered():
    assert up.newest([entry("v0.4.1"), entry("v0.4.0")], "0.4.1") is None
    assert up.newest([entry("v0.9.0"), entry("v0.10.0"), entry("v0.8")], "0.4.1").version == "0.10.0"       # numbers, not text
    assert up.newest([entry("v0.6.0", assets=[]), entry("v0.5.0")], "0.4.1").version == "0.5.0"
    for bad in (entry("v1.0.0", draft=True), entry("v1.0.0", prerelease=True), entry("nightly"),
                entry("v1.0.0", browser_download_url="https://evil.example/OpenDive-mac.dmg"),
                entry("v1.0.0", digest=None), entry("v1.0.0", size=0), entry("v1.0.0", name="other.dmg")):
        assert up.newest([bad], "0.4.1") is None


def test_notes_are_readable():
    assert up.newest([entry("v1.0.0")], "0.4.1").notes == ("A new thing: esc", "Two")


class Stream:
    def __init__(self, data):
        self.data = data

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass

    def raise_for_status(self):
        pass

    def iter_bytes(self, n):
        return (self.data[i:i + n] for i in range(0, len(self.data), n))


def test_a_changed_download_is_refused(tmp_path, monkeypatch):
    import httpx

    rel, seen = up.newest([entry("v1.0.0")], "0.4.1"), []
    monkeypatch.setattr(httpx, "stream", lambda *a, **k: Stream(DATA))
    assert up.download(rel, tmp_path / "a", seen.append, lambda: False) and seen[-1] == 1 and (tmp_path / "a").read_bytes() == DATA
    assert up.download(rel, tmp_path / "a", seen.append, lambda: True) is False
    for wrong in (b"y" + DATA[1:], DATA[:-1], DATA + b"more"):
        monkeypatch.setattr(httpx, "stream", lambda *a, **k: Stream(wrong))
        with pytest.raises(up.UpdateError):
            up.download(rel, tmp_path / "a", seen.append, lambda: False)


def updater(tmp_path, feed, app=None, version="0.4.1"):
    def fetch():
        if isinstance(feed, Exception):
            raise feed
        return feed
    states = []
    u = up.Updater(app, lambda: states.append(u.state), lambda fn: fn(), up.Memory(tmp_path / "u.json"), fetch, version)
    return u, states


def test_checking_once_a_day_and_telling_once(tmp_path):
    u, states = updater(tmp_path, [entry("v0.5.0")])
    assert u.due()
    u.check()
    u._work.join()
    assert states == ["checking", "available"] and not u.due() and u.news() and not u.news()
    u.memory.write(checked=time.time() - up.EVERY_S - 1)
    assert u.due()
    off, states = updater(tmp_path, OSError("offline"))
    off.check()
    off._work.join()
    assert states[-1] == "error" and off.due()                                # tries again, does not count as checked


def test_after_the_restart(tmp_path):
    app = tmp_path / "OpenDive.app"
    left, other = tmp_path / (up.STAGE + "abc"), tmp_path / "keep"
    for d in (app, left, other):
        d.mkdir()
    u, _ = updater(tmp_path, [], str(app))
    assert u.after_start() == "" and not left.exists() and other.exists() and app.exists()
    u.memory.write(installing="0.4.1")
    assert u.after_start() == "updated" and u.after_start() == ""
    u.memory.write(installing="0.5.0")
    assert u.after_start() == "failed"


def test_copies_that_cannot_replace_themselves(tmp_path):
    assert "git pull" in up.cannot_install(None)
    app = tmp_path / "OpenDive.app"
    (app / "Contents/Resources/python").mkdir(parents=True)
    assert up.cannot_install(str(app)) == ""
    if getattr(os, "getuid", int)():             # not as root, and not on Windows
        tmp_path.chmod(0o555)
        try:
            assert "account" in up.cannot_install(str(app))
        finally:
            tmp_path.chmod(0o755)


def bundle(folder, version, ident=up.BUNDLE_ID, says=None):
    app = folder / "OpenDive.app"
    (app / "Contents/MacOS").mkdir(parents=True)
    exe = app / "Contents/MacOS/OpenDive"
    exe.write_text(f"#!/bin/sh\necho {says or version}\n")
    exe.chmod(0o755)
    (app / "Contents/Info.plist").write_bytes(plistlib.dumps(
        {"CFBundleIdentifier": ident, "CFBundleShortVersionString": version, "CFBundleExecutable": "OpenDive"}))
    subprocess.run(["codesign", "--force", "--sign", "-", app], check=True, capture_output=True)
    return app


@mac_only
def test_only_an_intact_and_matching_app_is_accepted(tmp_path):
    rel = up.newest([entry("v0.5.0")], "0.4.1")
    old = bundle(tmp_path / "old", "0.4.1")
    up.inspect(bundle(tmp_path / "good", "0.5.0"), rel, old)
    for name, kw in (("version", {"version": "0.4.9"}), ("id", {"version": "0.5.0", "ident": "x.y"}),
                     ("broken", {"version": "0.5.0", "says": "crash"})):
        with pytest.raises(up.UpdateError):
            up.inspect(bundle(tmp_path / name, **kw), rel, old)
    touched = bundle(tmp_path / "touched", "0.5.0")
    (touched / "Contents/MacOS/OpenDive").write_text("#!/bin/sh\necho 0.5.0 # changed\n")
    with pytest.raises(up.UpdateError):
        up.inspect(touched, rel, old)


@mac_only
@pytest.mark.parametrize("new_there", (True, False))
def test_the_swap_waits_and_never_loses_the_app(tmp_path, new_there):
    app, stage = tmp_path / "OpenDive.app", tmp_path / "stage"
    for d, text in ((app, "old"), (stage / "OpenDive.app", "new")):
        if text == "old" or new_there:
            d.mkdir(parents=True)
            (d / "v").write_text(text)
    stage.mkdir(exist_ok=True)
    running = subprocess.Popen(["sleep", "0.6"])
    script = up.SWAP.replace("exec /usr/bin/open", "echo opened")
    p = subprocess.Popen(["sh", "-c", script, "sh", str(running.pid), str(app), str(stage / "OpenDive.app"), str(stage / "old.app")],
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    time.sleep(0.2)
    assert (app / "v").read_text() == "old"
    running.wait()
    assert b"opened" in p.communicate(timeout=5)[0]
    assert (app / "v").read_text() == ("new" if new_there else "old")


@mac_only
def test_the_window_has_words_for_every_state(tmp_path):
    from AppKit import NSApplication

    from opendive.platforms.macos.update_window import UpdateWindow

    NSApplication.sharedApplication()
    app = tmp_path / "OpenDive.app"
    (app / "Contents/Resources/python").mkdir(parents=True)
    u, _ = updater(tmp_path, [], str(app))
    w = UpdateWindow.alloc().init().build(u)
    u.release = up.newest([entry("v0.5.0")], "0.4.1")
    calls = []
    u.install, u.cancel = lambda: calls.append("install"), lambda: calls.append("cancel")
    for state, main, other in (("checking", "", "Close"), ("current", "Nice", ""), ("available", "Update", "Later"),
                               ("downloading", "", "Cancel"), ("installing", "", ""), ("ready", "", ""), ("error", "Try again", "Close")):
        u.state = state
        w.refresh()
        assert (str(w.main.title()), str(w.other.title())) == (main, other) and str(w.title.stringValue())
        assert w.main.isHidden() == (not main) and w.bar.isHidden() == (state not in ("downloading", "installing", "ready"))
    w.act()
    u.state = "downloading"
    w.dismiss()
    assert calls == ["install", "cancel"]
