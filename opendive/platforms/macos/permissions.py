"""macOS privacy permissions OpenDive needs, and where to grant them. Only the user can switch them on."""
from __future__ import annotations

from dataclasses import dataclass

_PANE = "x-apple.systempreferences:com.apple.preference.security?Privacy_"


@dataclass(frozen=True)
class Permission:
    key: str
    title: str
    why: str
    pane: str


ALL = (
    Permission("screen", "Screen Recording", "see what is on your screen", _PANE + "ScreenCapture"),
    Permission("accessibility", "Accessibility", "click, type and find buttons", _PANE + "Accessibility"),
    Permission("microphone", "Microphone", "hear your requests", _PANE + "Microphone"),
)


def granted(key: str) -> bool:
    if key == "screen":
        import Quartz

        return bool(Quartz.CGPreflightScreenCaptureAccess())
    if key == "accessibility":
        import ApplicationServices as A

        return bool(A.AXIsProcessTrusted())
    import AVFoundation as AV

    return AV.AVCaptureDevice.authorizationStatusForMediaType_(AV.AVMediaTypeAudio) == 3


def microphone(then) -> None:
    """Call then(allowed), asking the user first if macOS has not asked yet. A denied microphone records silence
    without any error, so this has to be checked."""
    import AVFoundation as AV

    state = AV.AVCaptureDevice.authorizationStatusForMediaType_(AV.AVMediaTypeAudio)
    if state == 0:
        AV.AVCaptureDevice.requestAccessForMediaType_completionHandler_(AV.AVMediaTypeAudio, lambda ok: then(bool(ok)))
    else:
        then(state == 3)


def wait_for(ask, timeout: float = 90.0) -> bool:
    """Run ask(done) and wait for the user's answer. Never call it on the main thread."""
    import threading

    answer, ready = [False], threading.Event()

    def done(ok):
        answer[0] = bool(ok)
        ready.set()
    ask(done)
    ready.wait(timeout)
    return answer[0]


def request(key: str) -> None:
    """Show the system prompt (macOS shows each only once) and open the matching settings page."""
    if key == "screen":
        import Quartz

        Quartz.CGRequestScreenCaptureAccess()
    elif key == "accessibility":
        import ApplicationServices as A

        A.AXIsProcessTrustedWithOptions({A.kAXTrustedCheckOptionPrompt: True})
    else:
        import AVFoundation as AV

        if AV.AVCaptureDevice.authorizationStatusForMediaType_(AV.AVMediaTypeAudio) == 0:
            AV.AVCaptureDevice.requestAccessForMediaType_completionHandler_(AV.AVMediaTypeAudio, lambda ok: None)
            return                                  # the prompt itself is enough the first time
    open_pane(key)


def forget() -> None:
    """Take back OpenDive's own permissions. After an update that macOS sees as a different app the switches in System
    Settings still look on but do nothing; without the old entries the prompts work again."""
    import subprocess

    for service in ("ScreenCapture", "Accessibility", "Microphone", "SpeechRecognition", "Reminders", "AddressBook", "AppleEvents"):
        subprocess.run(["/usr/bin/tccutil", "reset", service, "org.opendive.OpenDive"], capture_output=True, timeout=10)


def open_pane(key: str) -> None:
    from AppKit import NSURL, NSWorkspace

    pane = next(p.pane for p in ALL if p.key == key)
    NSWorkspace.sharedWorkspace().openURL_(NSURL.URLWithString_(pane))


def missing() -> list[Permission]:
    return [p for p in ALL if not granted(p.key)]
