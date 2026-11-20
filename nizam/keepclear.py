"""Windows that fill the screen stop at the team chip: macOS reserves room only for the menu bar
and the Dock, so other apps' windows are pulled back through Accessibility."""
from __future__ import annotations

import os

import ApplicationServices as AX
import objc
from AppKit import NSApplicationActivationPolicyRegular, NSScreen, NSTimer, NSWorkspace
from CoreFoundation import CFRunLoopAddSource, CFRunLoopGetMain, CFRunLoopRemoveSource, kCFRunLoopDefaultMode
from Foundation import NSObject

from . import chip

LAUNCH_RETRIES = 5
_guard = None


def trusted(prompt: bool = False) -> bool:
    return bool(AX.AXIsProcessTrustedWithOptions({AX.kAXTrustedCheckOptionPrompt: prompt}))


def _attr(element, name):
    err, value = AX.AXUIElementCopyAttributeValue(element, name, None)
    return None if err else value


def _value(element, name, kind):
    raw = _attr(element, name)
    if raw is None:
        return None
    ok, v = AX.AXValueGetValue(raw, kind, None)
    return v if ok else None


def _top_down(rect, primary_h):
    return (rect.origin.x, primary_h - rect.origin.y - rect.size.height, rect.size.width, rect.size.height)


@objc.callbackFor(AX.AXObserverCreate)
def _resized(_observer, element, _notification, _refcon):
    if _guard is not None:
        _guard.clear(element)


class WindowGuard(NSObject):
    panel = objc.ivar()
    gap = objc.ivar()
    observers = objc.ivar()
    waiting = objc.ivar()

    def initWithPanel_gap_(self, panel, gap):
        self = objc.super(WindowGuard, self).init()
        if self is None:
            return None
        self.panel, self.gap, self.observers, self.waiting = panel, gap, {}, None
        return self

    @objc.python_method
    def start(self):
        global _guard
        _guard = self
        if self.observers:
            return
        if not trusted(prompt=True):
            if self.waiting is None:
                self.waiting = NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
                    2.0, self, "checkTrust:", None, True)
            return
        # A hung app would otherwise freeze Nizam for AX's default six seconds on every call.
        AX.AXUIElementSetMessagingTimeout(AX.AXUIElementCreateSystemWide(), 0.5)
        ws = NSWorkspace.sharedWorkspace()
        ws.notificationCenter().addObserver_selector_name_object_(
            self, "appLaunched:", "NSWorkspaceDidLaunchApplicationNotification", None)
        ws.notificationCenter().addObserver_selector_name_object_(
            self, "appQuit:", "NSWorkspaceDidTerminateApplicationNotification", None)
        for app in ws.runningApplications():
            self._watch(app, 0)

    @objc.python_method
    def stop(self):
        global _guard
        if self.waiting is not None:
            self.waiting.invalidate()
            self.waiting = None
        NSWorkspace.sharedWorkspace().notificationCenter().removeObserver_(self)
        for pid in list(self.observers):
            self._unwatch(pid)
        if _guard is self:
            _guard = None

    def checkTrust_(self, _timer):
        if trusted():
            self.waiting.invalidate()
            self.waiting = None
            self.start()

    def appLaunched_(self, note):
        self._watch(note.userInfo()["NSWorkspaceApplicationKey"], 0)

    def appQuit_(self, note):
        self._unwatch(note.userInfo()["NSWorkspaceApplicationKey"].processIdentifier())

    def retryWatch_(self, args):
        self._watch(*args)

    @objc.python_method
    def _watch(self, app, attempt):
        pid = app.processIdentifier()
        if (pid in self.observers or pid == os.getpid() or app.isTerminated()
                or app.activationPolicy() != NSApplicationActivationPolicyRegular):
            return
        err, observer = AX.AXObserverCreate(pid, _resized, None)
        if not err:
            err = AX.AXObserverAddNotification(
                observer, AX.AXUIElementCreateApplication(pid), AX.kAXWindowResizedNotification, None)
        if err:
            # A freshly launched app answers Accessibility only once it has finished starting up.
            if attempt < LAUNCH_RETRIES:
                self.performSelector_withObject_afterDelay_("retryWatch:", (app, attempt + 1), 1.0)
            return
        source = AX.AXObserverGetRunLoopSource(observer)
        CFRunLoopAddSource(CFRunLoopGetMain(), source, kCFRunLoopDefaultMode)
        self.observers[pid] = (observer, source)

    @objc.python_method
    def _unwatch(self, pid):
        entry = self.observers.pop(pid, None)
        if entry:
            CFRunLoopRemoveSource(CFRunLoopGetMain(), entry[1], kCFRunLoopDefaultMode)

    @objc.python_method
    def clear(self, window):
        screen = self.panel.screen()
        if not self.panel.isVisible() or screen is None:
            return
        if _attr(window, "AXSubrole") != "AXStandardWindow" or _attr(window, "AXFullScreen"):
            return
        pos = _value(window, "AXPosition", AX.kAXValueCGPointType)
        size = _value(window, "AXSize", AX.kAXValueCGSizeType)
        if pos is None or size is None:
            return
        primary_h = NSScreen.screens()[0].frame().size.height
        frame = chip.clear_of_chip((pos.x, pos.y, size.width, size.height),
                                   _top_down(self.panel.frame(), primary_h),
                                   _top_down(screen.visibleFrame(), primary_h), self.gap)
        if frame is None:
            return
        if frame[1] != pos.y:
            AX.AXUIElementSetAttributeValue(window, "AXPosition", AX.AXValueCreate(
                AX.kAXValueCGPointType, AX.CGPoint(frame[0], frame[1])))
        AX.AXUIElementSetAttributeValue(window, "AXSize", AX.AXValueCreate(
            AX.kAXValueCGSizeType, AX.CGSize(frame[2], frame[3])))
