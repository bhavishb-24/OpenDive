"""System notifications. macOS asks the user once whether they want them."""
from __future__ import annotations

import logging

import objc
import UserNotifications as UN
from Foundation import NSObject
from PyObjCTools import AppHelper

log = logging.getLogger("opendive.macos.notify")
_BANNER = (1 << 4) | (1 << 3)                     # banner + list


class Notifier(NSObject, protocols=[objc.protocolNamed("UNUserNotificationCenterDelegate")]):
    @objc.python_method
    def build(self, clicked):
        """clicked() runs on the main thread. Call this while the app starts: a click may be what started it."""
        self.clicked = clicked
        self.center = UN.UNUserNotificationCenter.currentNotificationCenter()
        self.center.setDelegate_(self)
        return self

    @objc.python_method
    def send(self, title: str, body: str, tag: str, otherwise, after_s: float = 0) -> None:
        """otherwise() runs on the main thread when the user does not want notifications."""
        def allowed(ok, error):
            if not ok:
                AppHelper.callAfter(otherwise)
                return
            c = UN.UNMutableNotificationContent.alloc().init()
            c.setTitle_(title)
            c.setBody_(body)
            c.setSound_(UN.UNNotificationSound.defaultSound())
            self.center.addNotificationRequest_withCompletionHandler_(
                UN.UNNotificationRequest.requestWithIdentifier_content_trigger_(
                    tag, c, UN.UNTimeIntervalNotificationTrigger.triggerWithTimeInterval_repeats_(after_s, False) if after_s else None),
                lambda e: log.warning("notification failed: %s", e) if e else None)
        self.center.requestAuthorizationWithOptions_completionHandler_(
            UN.UNAuthorizationOptionAlert | UN.UNAuthorizationOptionSound, allowed)

    @objc.python_method
    def clear(self, tag: str) -> None:
        self.center.removeDeliveredNotificationsWithIdentifiers_([tag])
        self.center.removePendingNotificationRequestsWithIdentifiers_([tag])

    def userNotificationCenter_willPresentNotification_withCompletionHandler_(self, center, note, done):
        done(_BANNER)

    def userNotificationCenter_didReceiveNotificationResponse_withCompletionHandler_(self, center, response, done):
        if str(response.actionIdentifier()) == "com.apple.UNNotificationDefaultActionIdentifier" and \
                str(response.notification().request().identifier()) == "update":
            AppHelper.callAfter(self.clicked)
        done()


def make(clicked):
    """None outside an app bundle, where macOS has no notifications to offer."""
    from .app import bundle_path

    if bundle_path() is None:
        return None
    try:
        return Notifier.alloc().init().build(clicked)
    except Exception:
        log.exception("no notifications")
        return None
