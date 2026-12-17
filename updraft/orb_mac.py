"""The orb's windows on macOS: borderless, see-through, always-on-top panels that never
take focus from the app you are using, on every Space, and left out of screenshots.

The orb draws itself with PIL exactly as on Windows (orb.py); this module only puts
those pictures on screen and hands mouse input back to the orb. Positions and image
sizes are pixels (points x the main display's scale), like the rest of Updraft."""
from __future__ import annotations

import os
import signal

import AppKit
import objc
import Quartz
from PIL import Image, ImageChops

from .desktop.mac import UPDRAFT_TAG, scale

_COLLECTION = (AppKit.NSWindowCollectionBehaviorCanJoinAllSpaces | AppKit.NSWindowCollectionBehaviorStationary
               | AppKit.NSWindowCollectionBehaviorFullScreenAuxiliary | AppKit.NSWindowCollectionBehaviorIgnoresCycle)


def _cgimage(img: Image.Image):
    img = img.convert("RGBA")
    r, g, b, a = img.split()
    r, g, b = (ImageChops.multiply(c, a) for c in (r, g, b))
    data = Image.merge("RGBA", (r, g, b, a)).tobytes()
    w, h = img.size
    provider = Quartz.CGDataProviderCreateWithCFData(AppKit.NSData.dataWithBytes_length_(data, len(data)))
    return Quartz.CGImageCreate(w, h, 8, 32, w * 4, Quartz.CGColorSpaceCreateDeviceRGB(),
                                Quartz.kCGImageAlphaPremultipliedLast, provider, None, False,
                                Quartz.kCGRenderingIntentDefault)


def _injected(ev) -> bool:
    cg = ev.CGEvent()
    return cg is not None and Quartz.CGEventGetIntegerValueField(cg, Quartz.kCGEventSourceUserData) == UPDRAFT_TAG


class _OrbView(AppKit.NSView):
    """Hands the layer's mouse input to the orb, in pixels inside the layer."""

    def isFlipped(self):
        return True

    def acceptsFirstMouse_(self, ev):
        return True

    @objc.python_method
    def _local(self, ev):
        p = self.convertPoint_fromView_(ev.locationInWindow(), None)
        s = scale()
        return int(p.x * s), int(p.y * s)

    @objc.python_method
    def _send(self, fn, ev, with_xy: bool = True):
        if _injected(ev):
            return  # the agent never presses its own button
        try:
            if with_xy:
                fn(self.owner, *self._local(ev))
            else:
                fn(self.owner)
        except Exception:
            pass

    def mouseDown_(self, ev):
        self._send(self.orb.on_press, ev)

    def mouseDragged_(self, ev):
        self._send(self.orb.on_move, ev)

    def mouseMoved_(self, ev):
        self._send(self.orb.on_move, ev)

    def mouseUp_(self, ev):
        self._send(self.orb.on_release, ev)

    def rightMouseUp_(self, ev):
        self._send(self.orb.on_right, ev, with_xy=False)

    def updateTrackingAreas(self):
        objc.super(_OrbView, self).updateTrackingAreas()
        for t in list(self.trackingAreas()):
            self.removeTrackingArea_(t)
        opts = (AppKit.NSTrackingMouseMoved | AppKit.NSTrackingActiveAlways | AppKit.NSTrackingInVisibleRect)
        self.addTrackingArea_(AppKit.NSTrackingArea.alloc().initWithRect_options_owner_userInfo_(
            self.bounds(), opts, self, None))


class MacLayer:
    """One per-pixel-alpha window, the same shape as the Windows Layer: show(img, x, y) / hide()."""

    def __init__(self, orb, click_through: bool = False) -> None:
        style = AppKit.NSWindowStyleMaskBorderless | AppKit.NSWindowStyleMaskNonactivatingPanel
        p = AppKit.NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            ((0, 0), (1, 1)), style, AppKit.NSBackingStoreBuffered, False)
        p.setLevel_(AppKit.NSStatusWindowLevel)
        p.setOpaque_(False)
        p.setBackgroundColor_(AppKit.NSColor.clearColor())
        p.setHasShadow_(False)
        p.setHidesOnDeactivate_(False)
        p.setFloatingPanel_(True)
        p.setBecomesKeyOnlyIfNeeded_(True)
        p.setCollectionBehavior_(_COLLECTION)
        p.setIgnoresMouseEvents_(click_through)
        p.setAcceptsMouseMovedEvents_(True)
        if not os.environ.get("UPDRAFT_SHOW_IN_CAPTURE"):
            p.setSharingType_(AppKit.NSWindowSharingNone)  # never in the screenshots the brain sees
        v = _OrbView.alloc().initWithFrame_(((0, 0), (1, 1)))
        v.owner, v.orb = self, orb
        v.setWantsLayer_(True)
        v.layer().setContentsGravity_(Quartz.kCAGravityResize)
        p.setContentView_(v)
        self.panel, self.view = p, v
        self.pos = (0, 0)
        self.size = (1, 1)
        self.visible = False

    def show(self, img: Image.Image, x: int, y: int) -> None:
        s = scale()
        w, h = img.size
        top = AppKit.NSScreen.screens()[0].frame().size.height  # Cocoa counts y up from the main screen's bottom
        frame = ((x / s, top - (y + h) / s), (w / s, h / s))
        Quartz.CATransaction.begin()
        Quartz.CATransaction.setDisableActions_(True)
        self.panel.setFrame_display_(frame, False)
        lay = self.view.layer()
        lay.setContentsScale_(s)
        lay.setContents_(_cgimage(img))
        Quartz.CATransaction.commit()
        self.pos, self.size = (x, y), (w, h)
        if not self.visible:
            self.panel.orderFrontRegardless()
            self.visible = True

    def hide(self) -> None:
        if self.visible:
            self.panel.orderOut_(None)
            self.visible = False


def run(orb, until) -> None:
    """Build the windows and run the Cocoa loop on the main thread until until() is true."""
    app = AppKit.NSApplication.sharedApplication()
    app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyAccessory)  # no Dock icon, no menu bar
    orb.orb = MacLayer(orb)
    orb.bubble = MacLayer(orb)
    orb.menu = MacLayer(orb)
    orb.cursor = MacLayer(orb, click_through=True)
    orb.px = round(orb.BOX * orb.k)
    orb.x, orb.y = orb._initial_pos()
    stop = {"now": False}
    signal.signal(signal.SIGINT, lambda *_: stop.update(now=True))  # Ctrl+C in the terminal
    signal.signal(signal.SIGTERM, lambda *_: stop.update(now=True))

    def tick(_timer) -> None:
        if stop["now"] or until():
            app.stop_(None)
            ev = AppKit.NSEvent.otherEventWithType_location_modifierFlags_timestamp_windowNumber_context_subtype_data1_data2_(
                AppKit.NSEventTypeApplicationDefined, (0, 0), 0, 0, 0, None, 0, 0, 0)
            app.postEvent_atStart_(ev, True)  # stop_ takes effect on the next event
            return
        try:
            orb._frame()
        except Exception:
            pass

    orb._frame()
    orb._mac_timer = AppKit.NSTimer.scheduledTimerWithTimeInterval_repeats_block_(1 / 30, True, tick)
    app.run()
    for layer in (orb.orb, orb.bubble, orb.menu, orb.cursor):
        layer.hide()
