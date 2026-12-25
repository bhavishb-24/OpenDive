"""v0.4 Wayland: session selection logic and portal message handling with a fake portal (no D-Bus needed)."""
import os
import pytest

from opendive.platforms.linux import portal as P
from opendive.platforms.linux.wayland import Caps, compositor_family, is_wayland, plan_backends, session_type


def test_session_detection():
    assert session_type({"XDG_SESSION_TYPE": "wayland"}) == "wayland"
    assert session_type({"XDG_SESSION_TYPE": "x11", "WAYLAND_DISPLAY": "wayland-0"}) == "x11"
    assert session_type({"WAYLAND_DISPLAY": "wayland-0"}) == "wayland"
    assert session_type({"DISPLAY": ":0"}) == "x11"
    assert not is_wayland({"XDG_SESSION_TYPE": "x11", "XDG_CURRENT_DESKTOP": "XFCE"})


@pytest.mark.parametrize("env,fam", [
    ({"XDG_CURRENT_DESKTOP": "ubuntu:GNOME"}, "gnome"), ({"XDG_CURRENT_DESKTOP": "KDE"}, "kde"),
    ({"XDG_CURRENT_DESKTOP": "sway"}, "wlroots"), ({"HYPRLAND_INSTANCE_SIGNATURE": "x"}, "wlroots"),
    ({"XDG_CURRENT_DESKTOP": "XFCE"}, "other")])
def test_compositor_family(env, fam):
    assert compositor_family(env) == fam


FULL = Caps(portal=True, screencast=5, remote_desktop=2, global_shortcuts=1, pipewiresrc=True, layer_shell=True,
            uinput_writable=False, evdev=False, xwayland=True)


def test_gnome_uses_portals_and_xwayland_overlay():
    p = plan_backends(FULL, {"XDG_CURRENT_DESKTOP": "GNOME", "XDG_SESSION_TYPE": "wayland"})
    assert (p.capture, p.input, p.overlay, p.hotkeys) == ("portal", "portal", "xwayland", "portal")
    assert p.usable and p.missing == []


def test_kde_uses_layer_shell():
    p = plan_backends(FULL, {"XDG_CURRENT_DESKTOP": "KDE"})
    assert p.overlay == "layer-shell" and p.input == "portal"


def test_wlroots_without_remote_desktop_falls_back_to_uinput():
    caps = Caps(portal=True, screencast=4, remote_desktop=0, pipewiresrc=True, layer_shell=True, uinput_writable=True,
                evdev=True, xwayland=False)
    p = plan_backends(caps, {"XDG_CURRENT_DESKTOP": "sway"})
    assert (p.capture, p.input, p.overlay, p.hotkeys) == ("portal", "uinput", "layer-shell", "command")


def test_nothing_installed_gives_doctor_hints():
    p = plan_backends(Caps(), {"XDG_CURRENT_DESKTOP": "GNOME"})
    assert not p.usable
    text = " ".join(f"{w} {f}" for w, f in p.missing)
    assert "xdg-desktop-portal-gnome" in text and "gstreamer1.0-pipewire" in text and "uinput" in text
    assert "xwayland" in text


def test_preferences_override():
    caps = Caps(portal=True, screencast=5, remote_desktop=2, pipewiresrc=True, layer_shell=True, uinput_writable=True,
                evdev=True, xwayland=True)
    assert plan_backends(caps, {"XDG_CURRENT_DESKTOP": "KDE"}, input_pref="uinput").input == "uinput"
    assert plan_backends(caps, {"XDG_CURRENT_DESKTOP": "KDE"}, overlay_pref="xwayland").overlay == "xwayland"


def test_x11_session_never_routes_to_portal(monkeypatch):
    monkeypatch.setenv("XDG_SESSION_TYPE", "x11")
    monkeypatch.setattr(P, "PortalCapture", lambda *a, **k: (_ for _ in ()).throw(AssertionError("portal on X11")))
    monkeypatch.setattr(P, "make_wayland_input", lambda *a, **k: (_ for _ in ()).throw(AssertionError("portal on X11")))
    from opendive import input as inp

    assert type(inp.make_backend("dry-run")).__name__ == "DryRunBackend"
    from opendive.platforms.linux.wayland import overlay_mode, wants_xwayland_overlay

    assert overlay_mode() == "x11" and not wants_xwayland_overlay()


def test_gnome_wayland_wants_xwayland_overlay():
    from opendive.platforms.linux.wayland import wants_xwayland_overlay

    assert wants_xwayland_overlay({"XDG_SESSION_TYPE": "wayland", "XDG_CURRENT_DESKTOP": "GNOME"})
    assert not wants_xwayland_overlay({"XDG_SESSION_TYPE": "wayland", "XDG_CURRENT_DESKTOP": "GNOME"}, "layer-shell")


# --------------------------------------------------------------------------- portal messages

def test_request_path_and_responses():
    assert P.request_path(":1.42", "tok") == "/org/freedesktop/portal/desktop/request/1_42/tok"
    assert P.check_response(0, {"a": 1}, "x") == {"a": 1}
    with pytest.raises(P.PortalError, match="declined"):
        P.check_response(1, {}, "Start")
    with pytest.raises(P.PortalError, match="error"):
        P.check_response(2, {}, "Start")
    streams = P.parse_streams({"streams": [(57, {"position": (0, 0), "size": (1366, 768), "source_type": 1})]})
    assert streams == [{"node_id": 57, "x": 0, "y": 0, "w": 1366, "h": 768, "source_type": 1}]


class FakePortal:
    """Answers every Request with Response(0, results) on the predicted path, like xdg-desktop-portal."""

    sender = ":1.7"

    def __init__(self, restore_out="tok-2", code=0):
        self.calls, self.subs, self.restore_out, self.code = [], {}, restore_out, code

    s = staticmethod(lambda v: v)
    u = staticmethod(lambda v: v)
    b = staticmethod(lambda v: v)

    def subscribe(self, path, member, cb, iface="org.freedesktop.portal.Request"):
        self.subs[(path, member)] = cb
        return (path, member)

    def unsubscribe(self, sid):
        self.subs.pop(sid, None)

    def call(self, iface, method, signature, args, want_fd=False):
        self.calls.append((iface, method, args))
        if want_fd:
            return 11
        opts = args[-1] if args and isinstance(args[-1], dict) else {}
        tok = opts.get("handle_token")
        if tok is None:
            return ()
        results = {}
        if method == "CreateSession":
            results = {"session_handle": "/org/freedesktop/portal/desktop/session/1_7/s1"}
        if method == "Start":
            results = {"streams": [(42, {"position": (0, 0), "size": (1366, 768)})], "devices": 3,
                       "restore_token": self.restore_out}
        if method == "BindShortcuts":
            results = {"shortcuts": []}
        self.subs[(P.request_path(self.sender, tok), "Response")]((self.code, results))
        return (P.request_path(self.sender, tok),)


def test_remote_desktop_flow_and_restore_token(tmp_path):
    store = P.TokenStore(tmp_path / "portal.json")
    fake = FakePortal()
    c = P.PortalClient(fake, store, timeout=1)
    s = c.start(want_input=True)
    names = [(i, m) for i, m, _ in fake.calls]
    assert names == [("RemoteDesktop", "CreateSession"), ("RemoteDesktop", "SelectDevices"),
                     ("ScreenCast", "SelectSources"), ("RemoteDesktop", "Start"), ("ScreenCast", "OpenPipeWireRemote")]
    sel_dev = fake.calls[1][2][1]
    assert sel_dev["types"] == 3 and sel_dev["persist_mode"] == 2 and "restore_token" not in sel_dev
    assert s.pipewire_fd == 11 and s.streams[0]["node_id"] == 42 and s.remote_desktop
    assert store.get() == "tok-2"
    if os.name == "posix":
        assert oct((tmp_path / "portal.json").stat().st_mode)[-3:] == "600"
    assert not fake.subs                                         # every Request subscription was removed
    # second start: the saved token is passed back so the user is not asked again
    fake2 = FakePortal(restore_out="tok-3")
    P.PortalClient(fake2, store, timeout=1).start(want_input=True)
    assert fake2.calls[1][2][1]["restore_token"] == "tok-2" and store.get() == "tok-3"


def test_screencast_only_puts_persistence_on_select_sources(tmp_path):
    store = P.TokenStore(tmp_path / "p.json")
    store.put("old")
    fake = FakePortal()
    s = P.PortalClient(fake, store, timeout=1).start(want_input=False)
    assert fake.calls[0][0] == "ScreenCast" and not s.remote_desktop
    src = fake.calls[1][2][1]
    assert src["persist_mode"] == 2 and src["restore_token"] == "old" and src["types"] == 1


def test_user_declining_raises_clearly(tmp_path):
    with pytest.raises(P.PortalError, match="declined"):
        P.PortalClient(FakePortal(code=1), P.TokenStore(tmp_path / "p.json"), timeout=1).start()


@pytest.mark.skipif(__import__("sys").platform != "linux", reason="Linux-only (Wayland / opendive ctl)")
def test_portal_input_messages(tmp_path):
    fake = FakePortal()
    c = P.PortalClient(fake, P.TokenStore(tmp_path / "p.json"), timeout=1)
    s = c.start()
    fake.calls.clear()
    inp = P.PortalInput(c, s)
    inp.move(100, 200)
    inp.button(1, True)
    inp.button(5, True)
    inp.key("ctrl", True)
    inp.type_char("é")
    inp.type_char("€")
    m = [(x[1], x[2][2:]) for x in fake.calls]
    assert m[0] == ("NotifyPointerMotionAbsolute", (42, 100.0, 200.0)) and inp.pointer() == (100, 200)
    assert m[1] == ("NotifyPointerButton", (0x110, 1))
    assert m[2] == ("NotifyPointerAxisDiscrete", (0, 1))
    assert m[3] == ("NotifyKeyboardKeysym", (0xFFE3, 1))
    assert m[4] == ("NotifyKeyboardKeysym", (0xE9, 1)) and m[6] == ("NotifyKeyboardKeysym", (0x010020AC, 1))


def test_global_shortcuts_bind_and_activate(tmp_path):
    fake = FakePortal()
    fired = []
    hk = P.PortalHotkeys({"<Super>space": lambda: fired.append("palette"),
                          "<Super><Shift>space": lambda: fired.append("toggle")},
                         client=P.PortalClient(fake, P.TokenStore(tmp_path / "p.json"), timeout=1))
    hk.start()
    bind = [c for c in fake.calls if c[1] == "BindShortcuts"][0][2]
    assert bind[1][0] == ("opendive-0", {"description": "OpenDive <Super>space", "preferred_trigger": "LOGO+space"})
    hk.on_activated((hk.session, "opendive-1", 0, {}))
    hk.on_activated(("/other/session", "opendive-0", 0, {}))     # someone else's session: ignored
    assert fired == ["toggle"]
    assert P.accel_to_portal("<Control><Alt>t") == "CTRL+ALT+t"


@pytest.mark.skipif(__import__("sys").platform != "linux", reason="Linux-only (Wayland / opendive ctl)")
def test_gstreamer_pipeline_and_keysyms():
    d = P.pipeline_description(11, 42)
    assert "pipewiresrc fd=11 path=42" in d and "appsink" in d and "drop=true" in d
    assert P.keysym_for_char("a") == ord("a") and P.keysym_for_char("\n") == 0xFF0D
    assert P.keysym_for_name("Return") == 0xFF0D and P.keysym_for_name("super") == 0xFFEB
