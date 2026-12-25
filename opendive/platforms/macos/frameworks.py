"""Loads the macOS frameworks once, safely, before several threads use them."""
from __future__ import annotations

import threading

# PyObjC looks framework symbols up on first use, and two threads doing that at once can raise KeyError. Capture,
# grounding and input each run in their own thread, so everything they use is looked up once, under a lock.
# tests/test_macos.py checks that this list is complete.
_SYMBOLS = {
    "Quartz": """
        CGColorSpaceCreateDeviceRGB CGDataProviderCopyData CGDataProviderCreateWithCFData CGDisplayBounds CGEventCreate
        CGEventCreateKeyboardEvent CGEventCreateMouseEvent CGEventCreateScrollWheelEvent CGEventGetLocation
        CGEventKeyboardSetUnicodeString CGEventPost CGEventSetFlags CGEventSetIntegerValueField CGEventSetLocation
        CGEventSourceCreate CGEventSourceSetLocalEventsSuppressionInterval CGGetActiveDisplayList CGImageCreate
        CGImageGetBytesPerRow CGImageGetDataProvider CGImageGetHeight CGImageGetWidth CGMainDisplayID CGPoint CGSize
        kCGEventLeftMouseDown kCGEventLeftMouseDragged kCGEventLeftMouseUp kCGEventMouseMoved kCGEventOtherMouseDown
        kCGEventOtherMouseDragged kCGEventOtherMouseUp kCGEventRightMouseDown kCGEventRightMouseDragged
        kCGEventRightMouseUp kCGEventSourceStateHIDSystemState kCGEventSourceUserData kCGHIDEventTap
        kCGImageAlphaNoneSkipLast kCGMouseEventButtonNumber kCGMouseEventClickState kCGRenderingIntentDefault
        kCGScrollEventUnitLine""",
    "ApplicationServices": """
        AXIsProcessTrusted AXUIElementCopyAttributeValue AXUIElementCopyElementAtPosition
        AXUIElementCopyMultipleAttributeValues AXUIElementCreateApplication AXUIElementCreateSystemWide AXUIElementGetPid
        AXUIElementPerformAction AXUIElementSetAttributeValue AXUIElementSetMessagingTimeout AXValueCreate AXValueGetType AXValueGetTypeID
        AXValueGetValue CFGetTypeID kAXValueAXErrorType kAXValueCGPointType kAXValueCGSizeType""",
    "ScreenCaptureKit": "SCContentFilter SCScreenshotManager SCShareableContent SCStreamConfiguration",
    "Vision": "VNImageRequestHandler VNRecognizeTextRequest VNRequestTextRecognitionLevelAccurate",
    "AppKit": "NSRunningApplication NSScreen NSURL NSWorkspace",
}
_loaded = False
_lock = threading.Lock()


def load_frameworks() -> None:
    global _loaded
    if _loaded:
        return
    import importlib

    with _lock:
        for module, names in _SYMBOLS.items():
            m = importlib.import_module(module)
            for n in names.split():
                getattr(m, n)
        _loaded = True
