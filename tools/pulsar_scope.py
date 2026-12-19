#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Serafino Christian (Faghy) <fag@faghy.it>
"""
Pulsar Scope - modular patching GUI for the Creamware / Sonic Core Pulsar II (Qt / PySide6).

Talks to pulsard over /run/pulsard.sock (users of group "audio"). Desktop independent (GNOME, Plasma,
LXQt/LXDE, XFCE...): it uses Qt's Fusion style with its own dark palette.

  - left: library of DSP modules (search, drag onto the rack or double-click)
  - centre: the rack; drag from an output pad to an input pad to wire, select a cable and press Delete
    (or right-click) to remove it, double-click a module to set its unconnected inputs
  - bottom: sample rate and per-DSP load
"""

import json
import math
import os
import re
import socket
import sys

from PySide6.QtCore import QMimeData, QPointF, QRectF, Qt, QThread, QTimer, Signal
from PySide6.QtGui import (QAction, QBrush, QColor, QDrag, QFont, QKeySequence, QPainter, QPainterPath,
                           QPalette, QPen)
from PySide6.QtWidgets import (QApplication, QDialog, QDialogButtonBox, QDockWidget, QFileDialog, QFormLayout,
                               QGraphicsItem, QGraphicsPathItem, QGraphicsScene, QGraphicsView, QHBoxLayout,
                               QLabel, QLineEdit, QMainWindow, QMenu, QMessageBox, QProgressBar, QSlider,
                               QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget, QGridLayout)

import pulsar_values
import scope_device
from pulsar_widgets import Fader, Knob, Meter, Piano
from PySide6.QtWidgets import QComboBox, QFrame, QPushButton, QScrollArea

SOCKET = os.environ.get("PULSARD_SOCKET", "/run/pulsard.sock")
LAYOUT_FILE = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config")),
                           "pulsar-scope", "layout.json")
MIME = "application/x-pulsar-module"

# SCOPE-like colours
C_BG = QColor(40, 42, 46)
C_GRID = QColor(48, 50, 55)
C_PANEL = QColor(62, 64, 70)
C_PANEL_FIXED = QColor(52, 60, 72)
C_PANEL_DEV = QColor(78, 66, 50)
C_TITLE = QColor(28, 30, 33)
C_TEXT = QColor(220, 220, 220)
C_DIM = QColor(150, 150, 155)
C_SYNC = QColor(255, 160, 40)        # audio-rate (sync) pads and cables
C_ASYNC = QColor(90, 170, 255)       # control-rate (async) pads and cables
C_SEL = QColor(255, 255, 255)

PAD_R = 6
ROW_H = 20
NODE_W = 190
TITLE_H = 26


class DaemonError(Exception):
    pass


def request(req, timeout=30):
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            s.connect(SOCKET)
            s.sendall((json.dumps(req) + "\n").encode())
            buf = b""
            while not buf.endswith(b"\n"):
                chunk = s.recv(1 << 20)
                if not chunk:
                    break
                buf += chunk
    except OSError as e:
        raise DaemonError("cannot talk to pulsard (%s): %s" % (SOCKET, e))
    res = json.loads(buf)
    if not res.get("ok"):
        raise DaemonError(res.get("error", "unknown error"))
    return res


class CatalogThread(QThread):
    done = Signal(object)

    def __init__(self, what="catalog"):
        super().__init__()
        self.what = what

    def run(self):
        try:
            r = request({"cmd": self.what}, timeout=900)
            self.done.emit(r["modules"] if self.what == "catalog" else r["devices"])
        except DaemonError as e:
            self.done.emit(e)


# --------------------------------------------------------------------------- graphics items

class PadItem(QGraphicsItem):
    def __init__(self, node, kind, info):
        super().__init__(node)
        self.node, self.kind, self.info = node, kind, info      # kind: "in" / "out"
        self.index = info["index"]
        self.setAcceptHoverEvents(True)
        self.setToolTip("%s %d: %s%s" % ("input" if kind == "in" else "output", self.index,
                                         info.get("long") or info.get("name") or "",
                                         " (audio)" if info.get("sync") else " (control)"))
        self.hover = False

    def color(self):
        return C_SYNC if self.info.get("sync") else C_ASYNC

    def boundingRect(self):
        return QRectF(-PAD_R - 1, -PAD_R - 1, 2 * PAD_R + 2, 2 * PAD_R + 2)

    def paint(self, p, *_):
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QPen(C_SEL if self.hover else self.color().darker(150), 1.5))
        p.setBrush(self.color() if self.node.is_connected(self) else C_TITLE)
        p.drawEllipse(QPointF(0, 0), PAD_R, PAD_R)

    def hoverEnterEvent(self, e):
        self.hover = True
        self.update()

    def hoverLeaveEvent(self, e):
        self.hover = False
        self.update()

    def scene_pos(self):
        return self.scenePos()



class NodeItem(QGraphicsItem):
    def __init__(self, window, desc):
        super().__init__()
        self.win = window
        self.setFlags(QGraphicsItem.ItemIsMovable | QGraphicsItem.ItemIsSelectable |
                      QGraphicsItem.ItemSendsGeometryChanges)
        self.pads_in, self.pads_out = [], []
        self.update_desc(desc)

    def update_desc(self, desc):
        self.desc = desc
        self.id = desc["id"]
        for p in self.pads_in + self.pads_out:
            p.setParentItem(None)
            if p.scene():
                p.scene().removeItem(p)
        self.pads_in = [PadItem(self, "in", i) for i in desc["inputs"]]
        self.pads_out = [PadItem(self, "out", o) for o in desc["outputs"]]
        rows = max(len(self.pads_in), len(self.pads_out), 1)
        self.h = TITLE_H + rows * ROW_H + 8
        for k, p in enumerate(self.pads_in):
            p.setPos(0, TITLE_H + 10 + k * ROW_H)
        for k, p in enumerate(self.pads_out):
            p.setPos(NODE_W, TITLE_H + 10 + k * ROW_H)
        self.prepareGeometryChange()
        self.update()

    def is_connected(self, pad):
        return self.win.pad_connected(self.id, pad.kind, pad.index)

    def boundingRect(self):
        return QRectF(-PAD_R - 2, -2, NODE_W + 2 * PAD_R + 4, self.h + 4)

    def paint(self, p, *_):
        d = self.desc
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(0, 0, NODE_W, self.h)
        p.setPen(QPen(C_SEL if self.isSelected() else QColor(20, 20, 22), 1.5))
        p.setBrush(C_PANEL_FIXED if d.get("fixed") else (C_PANEL_DEV if d.get("kind") == "device" else C_PANEL))
        p.drawRoundedRect(r, 5, 5)
        p.setBrush(C_TITLE)
        p.setPen(Qt.NoPen)
        p.drawRoundedRect(QRectF(1, 1, NODE_W - 2, TITLE_H - 2), 4, 4)
        f = QFont()
        f.setPointSizeF(8.5)
        f.setBold(True)
        p.setFont(f)
        p.setPen(C_TEXT)
        title = d.get("title") or d.get("name") or d["id"]
        p.drawText(QRectF(8, 0, NODE_W - 60, TITLE_H), Qt.AlignVCenter | Qt.AlignLeft,
                   p.fontMetrics().elidedText(title, Qt.ElideRight, NODE_W - 60))
        f.setBold(False)
        f.setPointSizeF(7.5)
        p.setFont(f)
        p.setPen(C_DIM)
        badge = "DSP%d" % d["dsp"] if d.get("dsp") is not None else "PC"
        if d.get("kind") == "device":
            badge = "DEV " + badge
        p.drawText(QRectF(NODE_W - 52, 0, 46, TITLE_H), Qt.AlignVCenter | Qt.AlignRight, badge)
        p.setPen(C_TEXT)
        for pad in self.pads_in:
            name = pad.info.get("name") or str(pad.index)
            val = self.win.pad_value(self.id, pad.index)
            if val is not None and not self.is_connected(pad):
                prm = pulsar_values.param_for(d.get("file"), pad.info)
                name += " = %s" % prm.fmt(prm.from_raw(val, (self.win.status or {}).get("rate", 48000)))
            p.drawText(QRectF(PAD_R + 4, pad.y() - 8, NODE_W / 2 + 30, 16), Qt.AlignVCenter | Qt.AlignLeft, name)
        for pad in self.pads_out:
            p.drawText(QRectF(NODE_W / 2 - 10, pad.y() - 8, NODE_W / 2 - PAD_R, 16), Qt.AlignVCenter | Qt.AlignRight,
                       pad.info.get("name") or str(pad.index))

    def itemChange(self, change, value):
        if change == QGraphicsItem.ItemPositionHasChanged:
            self.win.node_moved(self)
        return super().itemChange(change, value)

    def mouseDoubleClickEvent(self, e):
        self.win.edit_values(self)

    def contextMenuEvent(self, e):
        m = QMenu()
        a_vals = m.addAction("Set input values…")
        a_del = m.addAction("Remove module")
        a_del.setEnabled(not self.desc.get("fixed"))
        act = m.exec(e.screenPos())
        if act == a_vals:
            self.win.edit_values(self)
        elif act == a_del:
            self.win.remove_node(self.id)


class WireItem(QGraphicsPathItem):
    def __init__(self, wire, src_pad, dst_pad):
        super().__init__()
        self.wire, self.src, self.dst = wire, src_pad, dst_pad
        self.setFlags(QGraphicsItem.ItemIsSelectable)
        self.setZValue(-1)
        self.sync = src_pad.info.get("sync", True)
        self.update_path()

    def update_path(self):
        self.setPath(bezier(self.src.scene_pos(), self.dst.scene_pos()))

    def paint(self, p, opt, w=None):
        c = C_SYNC if self.sync else C_ASYNC
        self.setPen(QPen(C_SEL if self.isSelected() else c, 3 if self.isSelected() else 2.2,
                         Qt.SolidLine, Qt.RoundCap))
        p.setRenderHint(QPainter.Antialiasing)
        super().paint(p, opt, w)

    def shape(self):
        s = QPainterPath()
        s.addPath(self.path())
        from PySide6.QtGui import QPainterPathStroker
        st = QPainterPathStroker()
        st.setWidth(10)
        return st.createStroke(self.path())

    def contextMenuEvent(self, e):
        m = QMenu()
        a = m.addAction("Remove cable")
        if m.exec(e.screenPos()) == a:
            self.scene().views()[0].win.disconnect_wire(self.wire)


def bezier(a, b):
    path = QPainterPath(a)
    dx = max(40.0, abs(b.x() - a.x()) * 0.5)
    path.cubicTo(QPointF(a.x() + dx, a.y()), QPointF(b.x() - dx, b.y()), b)
    return path


def s32(v):
    v &= 0xFFFFFFFF
    return v - (1 << 32) if v & 0x80000000 else v


def slider_range(info):
    """Slider covers 0..max of the pad (negative values are left out: they are rarely useful as constants)."""
    hi = info.get("max", 0)
    return (0, hi) if hi > 0 else (0, 0x7FFFFFFF)


def fmt_value(v, info):
    lo, hi = slider_range(info)
    return "%.1f%%" % (100.0 * (s32(v) - lo) / (hi - lo))


# --------------------------------------------------------------------------- view

class RackView(QGraphicsView):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self.setScene(QGraphicsScene(-2000, -2000, 6000, 4000))
        self.setRenderHint(QPainter.Antialiasing)
        self.setDragMode(QGraphicsView.NoDrag)
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.setAcceptDrops(True)
        self.setBackgroundBrush(C_BG)
        self.temp = None
        self.temp_from = None
        self.pan_from = None                 # view position where a pan (drag on empty area) started

    def drawBackground(self, p, rect):
        p.fillRect(rect, C_BG)
        p.setPen(QPen(C_GRID, 1))
        step = 24
        x = math.floor(rect.left() / step) * step
        while x < rect.right():
            p.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
            x += step
        y = math.floor(rect.top() / step) * step
        while y < rect.bottom():
            p.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))
            y += step

    # ---- wiring by drag
    def start_wire(self, pad):
        self.temp_from = pad
        self.temp = QGraphicsPathItem()
        self.temp.setPen(QPen(pad.color(), 2, Qt.DashLine))
        self.temp.setZValue(10)
        self.scene().addItem(self.temp)

    def mousePressEvent(self, e):
        # a press on a pad starts a cable; the view keeps receiving move/release events for the whole drag
        if e.button() == Qt.LeftButton:
            for it in self.items(e.position().toPoint()):
                if isinstance(it, PadItem):
                    self.start_wire(it)
                    e.accept()
                    return
        # pan: middle button anywhere, or left button on the empty area (Ctrl/Shift + left = rubber-band selection)
        on_empty = not self.items(e.position().toPoint())
        mods = e.modifiers() & (Qt.ControlModifier | Qt.ShiftModifier)
        if e.button() == Qt.MiddleButton or (e.button() == Qt.LeftButton and on_empty and not mods):
            if e.button() == Qt.LeftButton:
                self.scene().clearSelection()
            self.pan_from = e.position()
            self.viewport().setCursor(Qt.ClosedHandCursor)
            e.accept()
            return
        if e.button() == Qt.LeftButton and on_empty and mods:
            self.setDragMode(QGraphicsView.RubberBandDrag)
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if self.pan_from is not None:
            d = e.position() - self.pan_from
            self.pan_from = e.position()
            self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - int(round(d.x())))
            self.verticalScrollBar().setValue(self.verticalScrollBar().value() - int(round(d.y())))
            return
        if self.temp is not None:
            a = self.temp_from.scene_pos()
            b = self.mapToScene(e.position().toPoint())
            self.temp.setPath(bezier(a, b) if self.temp_from.kind == "out" else bezier(b, a))
            return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        if self.pan_from is not None:
            self.pan_from = None
            self.viewport().unsetCursor()
            return
        if self.dragMode() == QGraphicsView.RubberBandDrag:
            super().mouseReleaseEvent(e)
            self.setDragMode(QGraphicsView.NoDrag)
            return
        if self.temp is not None:
            self.scene().removeItem(self.temp)
            self.temp = None
            target = None
            for it in self.items(e.position().toPoint()):
                if isinstance(it, PadItem):
                    target = it
                    break
            src = self.temp_from
            self.temp_from = None
            if target is not None and target.kind != src.kind and target.node is not src.node:
                out, inp = (src, target) if src.kind == "out" else (target, src)
                self.win.connect_pads(out, inp)
            return
        super().mouseReleaseEvent(e)

    def wheelEvent(self, e):
        f = 1.15 if e.angleDelta().y() > 0 else 1 / 1.15
        z = self.transform().m11() * f
        if 0.2 <= z <= 3.0:
            self.scale(f, f)

    def fit_all(self):
        r = self.scene().itemsBoundingRect()
        if not r.isEmpty():
            self.fitInView(r.adjusted(-40, -40, 40, 40), Qt.KeepAspectRatio)
            if self.transform().m11() > 1.5:
                self.reset_zoom()
                self.centerOn(r.center())

    def reset_zoom(self):
        self.resetTransform()

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key_Delete, Qt.Key_Backspace):
            for it in self.scene().selectedItems():
                if isinstance(it, WireItem):
                    self.win.disconnect_wire(it.wire)
                elif isinstance(it, NodeItem) and not it.desc.get("fixed"):
                    self.win.remove_node(it.id)
            return
        super().keyPressEvent(e)

    # ---- drop from the library
    def dragEnterEvent(self, e):
        if e.mimeData().hasFormat(MIME):
            e.acceptProposedAction()

    def dragMoveEvent(self, e):
        if e.mimeData().hasFormat(MIME):
            e.acceptProposedAction()

    def dropEvent(self, e):
        f = bytes(e.mimeData().data(MIME)).decode()
        pos = self.mapToScene(e.position().toPoint())
        if f.startswith("dev:"):
            self.win.load_device(f[4:], pos)
        else:
            self.win.load_module(f, pos)
        e.acceptProposedAction()


class Library(QTreeWidget):
    def __init__(self):
        super().__init__()
        self.setHeaderHidden(True)
        self.setDragEnabled(True)

    def startDrag(self, actions):
        it = self.currentItem()
        if it is None or it.data(0, Qt.UserRole) is None:
            return
        m = it.data(0, Qt.UserRole)
        md = QMimeData()
        md.setData(MIME, (("dev:" + m["device"]) if "device" in m else m["file"]).encode())
        d = QDrag(self)
        d.setMimeData(md)
        d.exec(Qt.CopyAction)


# modules for other boards / hardware I/O (already in the base rack) are not offered
HIDDEN = ("apollo", "be-plate", "elektra", "luna", "c-plate", "xite", "satellite", "sdram", "bridge",
          " dest", " source", "adat", "s/pdif", "sp-dif", "spdif", "test")
CATEGORIES = [            # first match wins: the more specific groups come first
    ("MIDI", ("midi", "voice", "arpeg", "sequen", "note", "velocity")),
    ("Dynamics", ("comp", "limit", "gate", "expander", "dynamic")),
    ("Effects", ("reverb", "verb", "delay", "echo", "chorus", "flang", "phas", "distort", "drive", "pitch",
                 "vocod", "ring", "tremolo", "rotor", "leslie", "bitcrush", "rectif")),
    ("Filters & EQ", ("filter", "eq", "lowpass", "highpass", "bandpass", "notch", "formant", "vowel")),
    ("Envelopes", ("env", "adsr", "ahd")),
    ("Oscillators", ("osc", "sine", "saw", "pulse", "noise", "lfo")),
    ("Mixers & volume", ("mix", "add", "pan", "vol", "vca", "gain", "atten", "amp", "level", "fader", "split",
                         "nix", "sum")),
    ("Logic & control", ("and", "or ", "xor", "not", "flip", "sample", "hold", "switch", "multipl", "mult",
                         "logic", "compar", "trigger", "counter", "inv", "const", "slew", "smooth")),
]


def category(m):
    text = " %s %s %s " % (m["long"], m["name"], m["file"])
    t = text.lower()
    for cat, keys in CATEGORIES:
        if any(k in t for k in keys):
            return cat
    return "Other"


# --------------------------------------------------------------------------- value editor

class DevParam:
    """Adapter giving a device parameter (scope_device param spec) the Param interface used by Knob."""

    def __init__(self, q):
        self.q, self.name, self.unit = q, q["name"], q.get("unit") or ""
        self.spec = dict(q.get("spec") or {}, name=q["name"])
        self.lo = q["min"] if q.get("min") is not None else 0.0
        self.hi = q["max"] if q.get("max") is not None else 1.0
        self.default = q["default"] if q.get("default") is not None else self.lo

        curve = q.get("curve") if q.get("curve") in ("lin", "log", "db") else "lin"
        self._lin = pulsar_values.Param(self.name, self.unit, self.lo, self.hi, self.default, curve)

    def from_t(self, t):
        if self.spec.get("knob"):
            v = scope_device.knob_to_display(self.spec, min(max(t, 0.0), 1.0))
            if v is not None:
                return v
        return self._lin.from_t(t)

    def to_t(self, v):
        if self.spec.get("knob"):
            t = scope_device.display_to_knob(self.spec, v)
            if t is not None:
                return t
        return self._lin.to_t(v)

    def fmt(self, v):
        fmt = self.q.get("format")
        if fmt:
            try:
                return scope_device.c_format(fmt, v)
            except Exception:
                pass
        return pulsar_values.Param(self.name, self.unit).fmt(v)


def _strip_key(k):
    m = re.match(r"([A-Za-z]+)(\d+)$", k or "")
    return (0 if m.group(1) == "Ch" else 1, m.group(1), int(m.group(2))) if m else (2, k or "", 0)


class MixerPanel(QDialog):
    """SCOPE-like mixer front panel: one strip per channel (knobs, buttons, fader) + a master section.
    Built from the device params that carry a 'strip' (Ch<n> / Ax<n>); structural switches (Stereo, channel
    count, phase compensation) re-plan the device in pulsard, then the panel is rebuilt."""

    def __init__(self, win, node):
        super().__init__(win)
        self.win, self.node = win, node
        self.setWindowTitle((node.desc.get("title") or node.id) + " - mixer")
        self.resize(min(1500, win.width()), 580)
        self.meters = {}                       # (strip, side) -> Meter
        outer = QVBoxLayout(self)
        area = QScrollArea()
        area.setWidgetResizable(True)
        outer.addWidget(area, 1)
        body = QWidget()
        area.setWidget(body)
        row = QHBoxLayout(body)
        row.setSpacing(2)
        try:
            self.meter_keys = [(m["strip"], m["side"]) for m in
                               request({"cmd": "meters", "id": node.id}, timeout=3).get("meters", [])]
        except DaemonError:
            self.meter_keys = []
        strips, master = {}, []
        for q in node.desc.get("params", []):
            (strips.setdefault(q["strip"], []) if q.get("strip") else master).append(q)
        for key in sorted(strips, key=_strip_key):
            row.addWidget(self.strip(key, strips[key]))
        nk = max([sum(1 for q in v if not q.get("discrete")) - 1 for v in strips.values()] + [0])
        nb = max([sum(1 for q in v if q.get("discrete")) for v in strips.values()] + [0])
        self.resize(self.width(), min(960, 300 + 84 * nk + 30 * nb))
        row.addWidget(self.master(master))
        row.addStretch(1)
        info = QLabel("Channels appear when their input is connected (dimmed strips are not created yet). "
                      "Fader/knob: drag (Shift = fine), wheel, double-click = default.  "
                      "%s - DSP%s, %d cycles" % (node.desc.get("file", ""), node.desc.get("dsp"),
                                                 node.desc.get("cycles", 0)))
        info.setWordWrap(True)
        info.setStyleSheet("color: #888")
        outer.addWidget(info)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll_meters)
        if self.meters:
            self.timer.start(110)

    def poll_meters(self):
        if not self.isVisible():
            return
        try:
            ms = request({"cmd": "meters", "id": self.node.id}, timeout=2).get("meters", [])
        except DaemonError:
            self.timer.stop()
            return
        for m in ms:
            w = self.meters.get((m["strip"], m["side"]))
            if w is not None:
                w.set_db(m["db"])

    def closeEvent(self, e):
        self.timer.stop()
        super().closeEvent(e)

    def meter_widgets(self, strip):
        sides = [sd for (st, sd) in self.meter_keys if st == strip]
        out = []
        for sd in sorted(set(sides)):
            w = Meter(self, height=150)
            w.setToolTip("%s %s input level (dBFS)" % (strip, sd))
            self.meters[(strip, sd)] = w
            out.append(w)
        return out

    # widgets
    def control(self, q, label):
        cur = q.get("value") if q.get("value") is not None else q.get("default")
        ctl = (q.get("spec") or {}).get("control") or ""
        if q.get("discrete") and (q.get("max") or 0) - (q.get("min") or 0) <= 1:
            b = QPushButton(label)
            b.setCheckable(True)
            b.setChecked(bool(cur))
            b.setFixedWidth(64)
            b.setToolTip(q["name"] + ("  (changes the mixer structure)" if q.get("structure") else ""))
            if "mute" in label.lower():         # SCOPE mute buttons: lit = channel on
                b.setStyleSheet("QPushButton:checked { background: #5a8a3a; } "
                                "QPushButton:!checked { background: #8a3030; }")
                base = label

                def mute_text(on, b=b, base=base):
                    b.setText(base.replace("Mute", "On") if on else base.replace("Mute", "Muted"))
                mute_text(bool(cur))
                b.toggled.connect(mute_text)
            b.toggled.connect(lambda on, q=q: self.send(q, 1 if on else 0))
            return b, "button"
        prm = DevParam(q)
        prm.name = label
        if "Fader" in ctl or label.lower().endswith("fader") or label == "Fader":
            w = Fader(prm, cur, label=label)
            w.changed.connect(lambda v, q=q: self.send(q, v))
            return w, "fader"
        w = Knob(prm, cur, size=46)
        w.changed.connect(lambda v, q=q: self.send(q, v))
        return w, "knob"

    def column(self, title, items, dim=False, width=78, meters=()):
        box = QFrame()
        box.setFrameShape(QFrame.StyledPanel)
        box.setFixedWidth(width)
        box.setStyleSheet("QFrame { background: %s; border-radius: 4px; }" % ("#26262a" if dim else "#303036"))
        v = QVBoxLayout(box)
        v.setContentsMargins(3, 4, 3, 4)
        v.setSpacing(3)
        t = QLabel(title)
        t.setAlignment(Qt.AlignCenter)
        t.setStyleSheet("font-weight: bold; color: %s;" % ("#777" if dim else "#ddd"))
        v.addWidget(t)
        knobs = [w for w, k in items if k == "knob"]
        buttons = [w for w, k in items if k == "button"]
        faders = [w for w, k in items if k == "fader"]
        for w in knobs + buttons:
            v.addWidget(w, 0, Qt.AlignHCenter)
        v.addStretch(1)
        fr = QHBoxLayout()
        fr.setSpacing(1)
        fr.addStretch(1)
        for w in faders:
            fr.addWidget(w, 0, Qt.AlignBottom)
        for m in meters:
            fr.addWidget(m, 0, Qt.AlignBottom)
        fr.addStretch(1)
        v.addLayout(fr)
        box.setEnabled(not dim)
        return box

    SHORT = {"Invert Phase": "Phase Ø", "Pan Position": "Pan", "Stereo/Mono": "Stereo", "Position Hor": "Pos X",
             "Position Vert": "Pos Y", "divergence": "Diverg."}

    def label_of(self, q):
        b = q.get("base_name") or q["name"]
        m = re.search(r" #(\d+)$", q["name"])
        b = self.SHORT.get(b, b)
        if m:                                   # duplicated control (e.g. phase of the right channel)
            b += " R" if m.group(1) == "2" else " " + m.group(1)
        b = re.sub(r"^AUX Send (\d) Level$", r"Aux \1", b)
        return b

    @staticmethod
    def _order(q):
        b = q.get("base_name") or q["name"]
        m = re.search(r"(\d+)", b)
        return (0 if b.startswith("AUX") else 1, int(m.group(1)) if m else 0)

    def strip(self, key, qs):
        qs = sorted(qs, key=self._order)
        items = [self.control(q, self.label_of(q)) for q in qs]
        fad = [q for q in qs if "Fader" in ((q.get("spec") or {}).get("control") or "")]
        dim = all(q.get("inactive") for q in (fad or [q for q in qs if not q.get("structure")]))
        return self.column(key.replace("Ch", "Ch ").replace("Ax", "Aux "), items, dim,
                           width=78 + 9 * max(0, len([1 for st, _ in self.meter_keys if st == key]) - 0),
                           meters=self.meter_widgets(key))

    MASTER_SHORT = {"Activate Phase Compensation": "Phase comp.", "Phase Compensation": "Phase comp.",
                    "Reset Margin": "Reset peaks", "Margin Reset": "Reset peaks", "Select Channel": "Channels",
                    "Mute (MasterGroup)": "Mute", "Mute (Master)": "Mute", "MasterGroup": "Master",
                    "Fader Group (Fader Group)": "Master", "VU-Mode": "VU mode", "KillSolo": "Kill solo"}

    def master(self, qs):
        shown = [q for q in qs if not q["name"].startswith("MIDI")]
        items = []
        for q in shown:
            label = self.MASTER_SHORT.get(q["name"]) or re.sub(r"^AuxGroup (\d) ", r"Aux \1 ", q["name"])
            label = label.replace(" Pre Post", " pre").replace(" (AuxGroup)", "")
            label = re.sub(r" Fader$", "", label)
            w, kind = self.control(q, label)
            if kind == "button":
                w.setFixedWidth(84)
            items.append((w, kind))
        n_f = sum(1 for _, k in items if k == "fader")
        box = self.column("Master", items, False, width=max(110, 58 * max(1, n_f) + 20),
                          meters=self.meter_widgets("Master"))
        box.setStyleSheet(box.styleSheet() + " QPushButton { font-size: 8pt; padding: 2px; }")
        return box

    def send(self, q, v):
        if q.get("structure"):
            if self.win.call({"cmd": "set_param", "id": self.node.id, "name": q["name"], "value": v}) is None:
                return
            self.win.mark_dirty()
            self.win.refresh()
            node = self.win.nodes.get(self.node.id)
            if node is not None:
                p = MixerPanel(self.win, node)
                p.move(self.pos())
                p.show()
            self.close()
            return
        q["value"] = v
        self.win.set_param_live(self.node.id, q["name"], v)


class DevicePanel(QDialog):
    """Front panel of a SCOPE device: one knob per parameter (switches as buttons), applied live."""

    COLS = 6

    def __init__(self, win, node):
        super().__init__(win)
        self.win, self.node = win, node
        self.setWindowTitle(node.desc.get("title") or node.id)
        lay = QVBoxLayout(self)
        presets = []
        if not str(node.desc.get("file", "")).startswith("builtin:"):
            try:
                presets = request({"cmd": "presets", "id": node.id}).get("presets", [])
            except DaemonError:
                presets = []
        if presets:
            row = QHBoxLayout()
            row.addWidget(QLabel("Preset:"))
            self.preset_box = QComboBox()
            self.preset_box.addItem("(choose a preset)")
            for p in presets:
                self.preset_box.addItem(p["name"] + ("  [%s]" % p["category"] if p.get("category") else ""), p["index"])
            self.preset_box.activated.connect(self.load_preset)
            row.addWidget(self.preset_box, 1)
            lay.addLayout(row)
        grid = QGridLayout()
        lay.addLayout(grid)
        k = 0
        for q in node.desc.get("params", []):
            cur = q.get("value") if q.get("value") is not None else q.get("default")
            if q.get("discrete") and (q.get("max") or 0) - (q.get("min") or 0) <= 1 and q.get("unit", "") == "":
                b = QPushButton(q["name"])
                b.setCheckable(True)
                b.setChecked(bool(cur))
                b.setMinimumWidth(80)
                b.toggled.connect(lambda on, name=q["name"]: self.win.set_param_live(self.node.id, name, 1 if on else 0))
                w = b
            else:
                prm = DevParam(q)
                w = Knob(prm, cur)
                w.changed.connect(lambda val, name=q["name"]: self.win.set_param_live(self.node.id, name, val))
            grid.addWidget(w, k // self.COLS, k % self.COLS, Qt.AlignCenter)
            k += 1
        if k == 0:
            lay.addWidget(QLabel("This device has no parameters."))
        info = QLabel("%s - %d DSP modules on DSP%s, %d cycles" % (
            node.desc.get("file", ""), node.desc.get("modules", 0), node.desc.get("dsp"), node.desc.get("cycles", 0)))
        info.setStyleSheet("color: #888")
        lay.addWidget(info)

    def load_preset(self, i):
        idx = self.preset_box.itemData(i)
        if idx is None:
            return
        if self.win.call({"cmd": "load_preset", "id": self.node.id, "preset": idx}) is None:
            return
        self.win.mark_dirty()
        self.win.refresh()
        node = self.win.nodes.get(self.node.id)
        if node is not None:                    # reopen with the preset's values on the knobs
            p = DevicePanel(self.win, node)
            p.move(self.pos())
            p.show()
            p.preset_box.setCurrentIndex(i)
        self.close()


class KnobPanel(QDialog):
    """SCOPE-like control panel of a module: one knob per unconnected input, applied live."""

    COLS = 6

    def __init__(self, win, node, values):
        super().__init__(win)
        self.win, self.node = win, node
        self.setWindowTitle(node.desc.get("title") or node.id)
        rate = (win.status or {}).get("rate", 48000)
        lay = QVBoxLayout(self)
        grid = QGridLayout()
        lay.addLayout(grid)
        k = 0
        for pad in node.pads_in:
            info = pad.info
            name = info.get("long") or info.get("name") or str(pad.index)
            if node.is_connected(pad):
                lab = QLabel("%s\n(connected)" % (info.get("name") or name))
                lab.setAlignment(Qt.AlignCenter)
                lab.setStyleSheet("color: #888")
                w = lab
            else:
                param = pulsar_values.param_for(node.desc.get("file"), info)
                if not param.pad.settable:
                    continue
                raw = values.get(pad.index)
                v = param.from_raw(raw, rate) if raw is not None else param.default
                w = Knob(param, v)
                w.changed.connect(lambda val, idx=pad.index, prm=param: self.win.set_value_live(
                    self.node.id, idx, prm.raw(val, rate)))
            grid.addWidget(w, k // self.COLS, k % self.COLS, Qt.AlignCenter)
            k += 1
        if k == 0:
            lay.addWidget(QLabel("This module has no settable inputs."))
        warn = QLabel("Changes are applied immediately. Careful: oscillators are full scale.")
        warn.setStyleSheet("color: #e0a040")
        lay.addWidget(warn)


# --------------------------------------------------------------------------- main window

class MidiOut:
    """ALSA sequencer output of the on-screen keyboard, connected to pulsard's "Pulsar2 MIDI" client."""

    def __init__(self):
        self.tx, self.error = None, None

    @staticmethod
    def find_client(name="Pulsar2 MIDI"):
        try:
            with open("/proc/asound/seq/clients") as f:
                for line in f:
                    m = re.match(r'Client\s+(\d+)\s*:\s*"(.*)"', line)
                    if m and m.group(2) == name:
                        return int(m.group(1))
        except OSError:
            pass
        return None

    def send(self, data):
        try:
            if self.tx is None:
                import pulsar_midi
                cl = self.find_client()
                if cl is None:
                    raise RuntimeError("MIDI client 'Pulsar2 MIDI' not found (is pulsard running with MIDI?)")
                tx = pulsar_midi.SeqSender("Pulsar Scope keyboard")
                tx.connect_to(cl, 0)
                self.tx = tx
            self.tx.send(bytes(data))
            self.error = None
        except Exception as e:                # the keyboard must never break the GUI
            self.tx, self.error = None, str(e)
        return self.error


class KeyboardBar(QWidget):
    """Dock content: piano + octave/velocity/channel + panic."""

    def __init__(self, win):
        super().__init__()
        self.win, self.midi, self.channel = win, MidiOut(), 0
        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 2, 4, 4)
        row = QHBoxLayout()
        self.piano = Piano(self)
        self.piano.note_on.connect(lambda n, v: self.out([0x90 | self.channel, n, v]))
        self.piano.note_off.connect(lambda n: self.out([0x80 | self.channel, n, 0]))
        b_dn, b_up = QPushButton("Oct -"), QPushButton("Oct +")
        b_dn.clicked.connect(lambda: self.octave(-12))
        b_up.clicked.connect(lambda: self.octave(12))
        self.oct_label = QLabel()
        self.vel = QSlider(Qt.Horizontal)
        self.vel.setRange(1, 127)
        self.vel.setValue(100)
        self.vel.setMaximumWidth(120)
        self.vel.valueChanged.connect(self.set_velocity)
        self.vel_label = QLabel()
        self.ch = QComboBox()
        self.ch.addItems(["Ch %d" % (i + 1) for i in range(16)])
        self.ch.currentIndexChanged.connect(self.set_channel)
        panic = QPushButton("Panic")
        panic.setToolTip("All notes off")
        panic.clicked.connect(self.panic)
        self.info = QLabel("click the keys, or click here and play with the computer keys Z S X D C ... / Q 2 W 3 E ...")
        self.info.setStyleSheet("color: #888")
        for w in (b_dn, self.oct_label, b_up, QLabel("  Velocity"), self.vel, self.vel_label, self.ch, panic):
            row.addWidget(w)
        row.addWidget(self.info, 1)
        lay.addLayout(row)
        lay.addWidget(self.piano)
        self.set_velocity(100)
        self.octave(0)

    def octave(self, d):
        self.piano.set_base(self.piano.base + d)
        self.oct_label.setText("C%d" % (self.piano.base // 12 - 1))

    def set_velocity(self, v):
        self.piano.velocity = v
        self.vel_label.setText(str(v))

    def set_channel(self, c):
        self.piano.all_off()
        self.channel = c

    def panic(self):
        self.piano.all_off()
        for c in range(16):
            self.out([0xB0 | c, 123, 0])

    def out(self, data):
        err = self.midi.send(data)
        if err:
            self.info.setText(err)
            self.info.setStyleSheet("color: #e66")


class Window(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Pulsar Scope")
        self.resize(1300, 800)
        self.view = RackView(self)
        self.setCentralWidget(self.view)
        self.nodes, self.wire_items, self.status = {}, [], None
        self.layout = self.load_layout()

        # library
        dock = QDockWidget("Modules", self)
        w = QWidget()
        v = QVBoxLayout(w)
        self.search = QLineEdit()
        self.search.setPlaceholderText("search modules…")
        self.search.textChanged.connect(self.filter_library)
        self.lib = Library()
        self.lib.itemDoubleClicked.connect(self.library_double_click)
        v.addWidget(self.search)
        v.addWidget(self.lib)
        self.lib_info = QLabel("loading catalog…")
        self.lib_info.setWordWrap(True)
        v.addWidget(self.lib_info)
        dock.setWidget(w)
        self.addDockWidget(Qt.LeftDockWidgetArea, dock)
        self.lib.currentItemChanged.connect(self.show_module_info)

        # status bar: rate + DSP load
        self.rate_label = QLabel()
        self.statusBar().addWidget(self.rate_label)
        self.dsp_bars = []
        for d in range(6):
            b = QProgressBar()
            b.setFormat("DSP%d  %%p%%" % d)
            b.setMinimumWidth(96)
            b.setMaximumWidth(130)
            b.setTextVisible(True)
            self.statusBar().addPermanentWidget(b)
            self.dsp_bars.append(b)

        a = QAction("Refresh", self)
        a.setShortcut(QKeySequence.Refresh)
        a.triggered.connect(self.refresh)
        self.addAction(a)

        self.project_path, self.dirty = None, False
        fm = self.menuBar().addMenu("&File")
        for text, key, slot in (("&New (base configuration)", QKeySequence.New, self.new_project),
                                ("&Open project…", QKeySequence.Open, self.open_project),
                                ("&Save project", QKeySequence.Save, self.save_project),
                                ("Save project &as…", QKeySequence.SaveAs, self.save_project_as),
                                (None, None, None),
                                ("&Quit", QKeySequence.Quit, self.close)):
            if text is None:
                fm.addSeparator()
                continue
            act = fm.addAction(text)
            act.setShortcut(key)
            act.triggered.connect(slot)
        # on-screen MIDI keyboard
        self.kbd = KeyboardBar(self)
        kdock = QDockWidget("Keyboard", self)
        kdock.setObjectName("keyboard")
        kdock.setWidget(self.kbd)
        self.addDockWidget(Qt.BottomDockWidgetArea, kdock)

        vm = self.menuBar().addMenu("&View")
        for text, key, slot in (("Zoom to &fit", "Ctrl+0", self.view.fit_all),
                                ("&Reset zoom (100%)", "Ctrl+1", self.view.reset_zoom)):
            act = vm.addAction(text)
            act.setShortcut(QKeySequence(key))
            act.triggered.connect(slot)
        vm.addSeparator()
        vm.addAction(dock.toggleViewAction())
        vm.addAction(kdock.toggleViewAction())
        hm = self.menuBar().addMenu("&Help")
        hm.addAction("Mouse and keys…").triggered.connect(self.show_help)
        self.update_title()

        self.refresh()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(3000)
        self.cat_thread = CatalogThread()
        self.cat_thread.done.connect(self.fill_library)
        self.cat_thread.start()
        self.dev_thread = CatalogThread("devices")
        self.dev_thread.done.connect(self.fill_devices)
        self.dev_thread.start()

    # ---- daemon calls
    def call(self, req):
        try:
            return request(req)
        except DaemonError as e:
            QMessageBox.warning(self, "Pulsar Scope", str(e))
            return None

    def refresh(self):
        try:
            st = request({"cmd": "status"})
        except DaemonError as e:
            self.rate_label.setText(str(e))
            return
        self.status = st
        self.values = {(v["id"], v["in"]): v["value"] for v in st["values"]}
        self.rate_label.setText("  %d Hz  " % st["rate"])
        for d in st["dsps"]:
            b = self.dsp_bars[d["dsp"]]
            b.setMaximum(max(1, d["budget"]))
            b.setValue(min(d["cycles"], d["budget"]))
            pct = d["cycles"] / max(1, d["budget"])
            col = "#3c9a4a" if pct < 0.6 else ("#d08a1e" if pct < 0.85 else "#c83c3c")
            b.setStyleSheet("QProgressBar { text-align: center; } QProgressBar::chunk { background: %s; }" % col)
            b.setToolTip("DSP%d: %d modules, %d/%d cycles per sample, PM free %d, DM free %d words" %
                         (d["dsp"], d["modules"], d["cycles"], d["budget"], d["pm_free"], d["dm_free"]))
        seen = set()
        for k, desc in enumerate(st["nodes"]):
            seen.add(desc["id"])
            n = self.nodes.get(desc["id"])
            if n is None:
                n = NodeItem(self, desc)
                self.view.scene().addItem(n)
                pos = (self.saved_pos(st.get("gui", {}).get("layout", {}).get(desc["id"]), desc)
                       or self.saved_pos(self.layout.get(desc["id"]), desc)
                       or self.default_pos(desc, k))
                n.setPos(QPointF(*pos))
                self.nodes[desc["id"]] = n
            elif n.desc != desc:
                n.update_desc(desc)
        for nid in list(self.nodes):
            if nid not in seen:
                self.view.scene().removeItem(self.nodes.pop(nid))
        self.redraw_wires()

    @staticmethod
    def saved_pos(entry, desc):
        """A saved position is used only if it was saved for this very module: node ids are reused after the
        daemon restarts, so entries carry the title ([x, y, title]); [x, y] without title = just placed here."""
        if not entry:
            return None
        if len(entry) >= 3:
            return tuple(entry[:2]) if entry[2] == desc.get("title") else None
        return tuple(entry[:2]) if desc.get("fixed") or tuple(entry[:2]) in getattr(Window, "_fresh", []) else None

    def default_pos(self, desc, k):
        cols = {"pc_play": (0, 0), "n3": (0, 200), "n1": (0, 380),
                "n4": (300, 0), "n5": (300, 120), "n7": (300, 240), "n8": (300, 360),
                "n6": (600, 60), "n9": (600, 300), "n2": (900, 150), "pc_rec": (900, 360)}
        if desc["id"] in cols and desc.get("fixed"):
            return cols[desc["id"]]
        return self.free_pos(QPointF(300, 520))

    def free_pos(self, start):
        """First spot at or after `start` (row by row) where a new block does not overlap another one."""
        taken = [n.sceneBoundingRect().adjusted(-10, -10, 10, 10) for n in self.nodes.values() if n.scene()]
        x0, y = start.x(), start.y()
        for row in range(40):
            x = x0
            for col in range(8):
                r = QRectF(x, y, NODE_W + 2 * PAD_R, 90)
                if not any(r.intersects(t) for t in taken):
                    return (x, y)
                x += NODE_W + 60
            y += 110
        return (start.x(), start.y())

    def redraw_wires(self):
        for w in self.wire_items:
            self.view.scene().removeItem(w)
        self.wire_items = []
        self.connected = set()
        for w in self.status["wires"]:
            s, d = self.nodes.get(w["src"]), self.nodes.get(w["dst"])
            if s is None or d is None or w["out"] >= len(s.pads_out) or w["in"] >= len(d.pads_in):
                continue
            item = WireItem(w, s.pads_out[w["out"]], d.pads_in[w["in"]])
            self.view.scene().addItem(item)
            self.wire_items.append(item)
            self.connected.add((w["src"], "out", w["out"]))
            self.connected.add((w["dst"], "in", w["in"]))
        for n in self.nodes.values():
            n.update()

    def pad_connected(self, nid, kind, idx):
        return (nid, kind, idx) in getattr(self, "connected", set())

    def pad_value(self, nid, idx):
        return getattr(self, "values", {}).get((nid, idx))

    def node_moved(self, node):
        for w in self.wire_items:
            if w.src.node is node or w.dst.node is node:
                w.update_path()
        self.layout[node.id] = (node.pos().x(), node.pos().y(), node.desc.get("title"))
        if not getattr(self, "_refreshing", False) and node.isUnderMouse():
            self.mark_dirty()
        self.save_layout_later()

    # ---- actions
    def connect_pads(self, out_pad, in_pad):
        if self.call({"cmd": "connect", "src": out_pad.node.id, "out": out_pad.index,
                      "dst": in_pad.node.id, "in": in_pad.index}) is not None:
            self.mark_dirty()
            self.refresh()

    def disconnect_wire(self, w):
        if self.call({"cmd": "disconnect", "dst": w["dst"], "in": w["in"]}) is not None:
            self.mark_dirty()
            self.refresh()

    def remove_node(self, nid):
        if self.call({"cmd": "unload", "id": nid}) is not None:
            self.layout.pop(nid, None)
            self.mark_dirty()
            self.refresh()

    def load_module(self, file, pos):
        r = self.call({"cmd": "load", "file": file})
        if r is not None:
            fp = self.free_pos(pos)
            self.layout[r["id"]] = fp
            Window._fresh = getattr(Window, "_fresh", []) + [fp]
            self.save_layout_later()
            self.mark_dirty()
            self.refresh()

    def set_value(self, nid, idx, v):
        if self.call({"cmd": "set", "id": nid, "in": idx, "value": v}) is not None:
            self.mark_dirty()
            self.refresh()

    def edit_values(self, node):
        if node.desc.get("kind") == "device":
            if any(q.get("strip") for q in node.desc.get("params", [])):
                MixerPanel(self, node).show()
            else:
                DevicePanel(self, node).show()
            return
        if node.desc.get("fixed"):
            QMessageBox.information(self, "Pulsar Scope", "The levels of the base configuration are in the ALSA "
                                    "mixer (alsamixer: DSP Out, Input Monitor).")
            return
        vals = {i: v for (n, i), v in self.values.items() if n == node.id}
        KnobPanel(self, node, vals).show()

    def set_param_live(self, nid, name, value):
        try:
            request({"cmd": "set_param", "id": nid, "name": name, "value": value})
        except DaemonError as e:
            self.rate_label.setText(str(e))
            return
        n = self.nodes.get(nid)
        if n is not None:
            for q in n.desc.get("params", []):
                if q["name"] == name:
                    q["value"] = value
        self.mark_dirty()

    def load_device(self, file, pos):
        r = self.call({"cmd": "load_device", "file": file})
        if r is not None:
            fp = self.free_pos(pos)
            self.layout[r["id"]] = fp
            Window._fresh = getattr(Window, "_fresh", []) + [fp]
            self.save_layout_later()
            self.mark_dirty()
            self.refresh()

    def set_value_live(self, nid, idx, raw):
        """Knob moved: send the value without rebuilding the rack."""
        try:
            request({"cmd": "set", "id": nid, "in": idx, "value": raw})
        except DaemonError as e:
            self.rate_label.setText(str(e))
            return
        self.values[(nid, idx)] = raw
        self.mark_dirty()
        n = self.nodes.get(nid)
        if n is not None:
            n.update()

    # ---- library
    def library_double_click(self, it, _col=0):
        m = it.data(0, Qt.UserRole)
        if m is None:
            return
        pos = self.view.mapToScene(self.view.viewport().rect().center())
        if "device" in m:
            self.load_device(m["device"], pos)
        else:
            self.load_module(m["file"], pos)

    def fill_devices(self, devs):
        if isinstance(devs, Exception) or not devs:
            return
        top = QTreeWidgetItem(["SCOPE devices (%d)" % len(devs)])
        cats = {}
        for d in sorted(devs, key=lambda d: (d["category"], d["name"].lower())):
            cat = d["category"] or "Other"
            if cat not in cats:
                cats[cat] = QTreeWidgetItem([cat.replace("/", " / ")])
                top.addChild(cats[cat])
            it = QTreeWidgetItem([d["name"]])
            it.setData(0, Qt.UserRole, {"device": d["file"], "long": d["name"], "name": d["name"], "file": d["file"],
                                        "inputs": [{"name": n} for n in d["inputs"]],
                                        "outputs": [{"name": n} for n in d["outputs"]], "cycles": d["cycles"],
                                        "params": d["params"]})
            it.setToolTip(0, "%s\n%d DSP modules, %d cycles\nparameters: %s" % (
                d["file"], d["modules"], d["cycles"], ", ".join(d["params"]) or "-"))
            cats[cat].addChild(it)
        self.lib.insertTopLevelItem(0, top)
        top.setExpanded(True)

    def fill_library(self, cat):
        if isinstance(cat, Exception):
            self.lib_info.setText("catalog unavailable: %s" % cat)
            return
        mods = []
        for m in cat:
            m = dict(m, long=m["long"].strip(), name=m["name"].strip())
            label = (m["long"] or m["name"]).lower()
            if not m["long"] or m["fixed_dsp"] is not None or any(h in " " + label for h in HIDDEN):
                continue
            mods.append(m)
        groups = {}
        for m in sorted(mods, key=lambda m: m["long"].lower()):
            groups.setdefault(category(m), []).append(m)
        self.lib.clear()
        for cat_name in [c for c, _ in CATEGORIES] + ["Other"]:
            if cat_name not in groups:
                continue
            top = QTreeWidgetItem(["%s (%d)" % (cat_name, len(groups[cat_name]))])
            top.setFlags(top.flags() & ~Qt.ItemIsDragEnabled)
            for m in groups[cat_name]:
                it = QTreeWidgetItem([m["long"]])
                it.setData(0, Qt.UserRole, m)
                it.setToolTip(0, "%s - %s (%d cycles)" % (m["name"], m["file"], m["cycles"]))
                top.addChild(it)
            self.lib.addTopLevelItem(top)
        self.lib_info.setText("%d modules. Drag one onto the rack or double-click it." % len(mods))

    def filter_library(self, text):
        t = text.lower()

        def walk(item):
            m = item.data(0, Qt.UserRole)
            if m is not None:
                hide = bool(t) and t not in (m.get("long", "") + " " + m.get("name", "") + " " + m.get("file", "")).lower()
                item.setHidden(hide)
                return not hide
            shown = sum(walk(item.child(j)) for j in range(item.childCount()))
            item.setHidden(shown == 0)
            if t:
                item.setExpanded(shown > 0)
            return shown > 0

        for i in range(self.lib.topLevelItemCount()):
            walk(self.lib.topLevelItem(i))

    def show_module_info(self, it, _prev=None):
        if it is None or it.data(0, Qt.UserRole) is None:
            return
        m = it.data(0, Qt.UserRole)
        ins = ", ".join(p["name"] for p in m["inputs"]) or "-"
        outs = ", ".join(p["name"] for p in m["outputs"]) or "-"
        extra = ("<br>parameters: %s" % (", ".join(m["params"]) or "-")) if "device" in m else ""
        self.lib_info.setText("<b>%s</b><br>%s<br>in: %s<br>out: %s<br>%d cycles%s" %
                              (m["long"], m["file"], ins, outs, m["cycles"], extra))

    # ---- layout persistence
    def load_layout(self):
        try:
            with open(LAYOUT_FILE) as f:
                return {k: tuple(v) for k, v in json.load(f).items()}
        except (OSError, ValueError):
            return {}

    def save_layout_later(self):
        if not hasattr(self, "_save_timer"):
            self._save_timer = QTimer(self)
            self._save_timer.setSingleShot(True)
            self._save_timer.timeout.connect(self.save_layout)
        self._save_timer.start(1000)

    def save_layout(self):
        layout = {nid: (n.pos().x(), n.pos().y(), n.desc.get("title")) for nid, n in self.nodes.items()}
        self.layout.update(layout)
        try:
            request({"cmd": "set_gui", "gui": {"layout": layout}})     # kept with the rack and in projects
        except DaemonError:
            pass
        os.makedirs(os.path.dirname(LAYOUT_FILE), exist_ok=True)
        with open(LAYOUT_FILE, "w") as f:
            json.dump(self.layout, f)

    # ---- projects
    def show_help(self):
        QMessageBox.information(self, "Pulsar Scope", (
            "Rack\n"
            "  drag on an empty area (or middle button): move the view\n"
            "  mouse wheel: zoom   Ctrl+0: zoom to fit   Ctrl+1: 100%\n"
            "  Ctrl/Shift + drag on an empty area: select several blocks\n"
            "  drag from a pad to a pad: cable   Delete: remove the selection\n"
            "  double-click a block: knobs / values\n\n"
            "Keyboard\n"
            "  click the keys (drag for glissando), or click the keyboard and use the computer keys:\n"
            "  Z S X D C V G B H N J M = one octave, Q 2 W 3 E R 5 T 6 Y 7 U = the octave above"))

    def update_title(self):
        name = os.path.basename(self.project_path) if self.project_path else "untitled"
        self.setWindowTitle("%s%s - Pulsar Scope" % ("*" if self.dirty else "", name))

    def mark_dirty(self):
        self.dirty = True
        self.update_title()

    def confirm_discard(self):
        if not self.dirty:
            return True
        r = QMessageBox.question(self, "Pulsar Scope", "The current rack has unsaved changes. Discard them?",
                                 QMessageBox.Discard | QMessageBox.Cancel)
        return r == QMessageBox.Discard

    def clear_rack(self):
        for n in list(self.nodes.values()):
            self.view.scene().removeItem(n)
        self.nodes.clear()
        self.layout = {}

    def new_project(self):
        if not self.confirm_discard():
            return
        if self.call({"cmd": "reset"}) is None:
            return
        self.clear_rack()
        self.project_path, self.dirty = None, False
        self.update_title()
        self.refresh()

    def open_project(self):
        if not self.confirm_discard():
            return
        path, _ = QFileDialog.getOpenFileName(self, "Open project", os.path.expanduser("~"),
                                              "Pulsar projects (*.pulsar);;All files (*)")
        if not path:
            return
        try:
            with open(path) as f:
                prj = json.load(f)
        except (OSError, ValueError) as e:
            QMessageBox.warning(self, "Pulsar Scope", "Cannot read %s: %s" % (path, e))
            return
        r = self.call({"cmd": "load_project", "project": prj})
        if r is None:
            return
        self.clear_rack()
        self.project_path, self.dirty = path, False
        self.update_title()
        self.refresh()
        if r.get("errors"):
            QMessageBox.warning(self, "Pulsar Scope", "Project loaded with problems:\n\n" + "\n".join(r["errors"]))

    def save_project(self):
        if not self.project_path:
            return self.save_project_as()
        self.save_layout()
        r = self.call({"cmd": "save_project"})
        if r is None:
            return False
        try:
            with open(self.project_path, "w") as f:
                json.dump(r["project"], f, indent=1)
        except OSError as e:
            QMessageBox.warning(self, "Pulsar Scope", "Cannot save %s: %s" % (self.project_path, e))
            return False
        self.dirty = False
        self.update_title()
        return True

    def save_project_as(self):
        path, _ = QFileDialog.getSaveFileName(self, "Save project", self.project_path or os.path.expanduser("~/untitled.pulsar"),
                                              "Pulsar projects (*.pulsar)")
        if not path:
            return False
        if not path.endswith(".pulsar"):
            path += ".pulsar"
        self.project_path = path
        return self.save_project()

    def closeEvent(self, e):
        if self.confirm_discard():
            e.accept()
        else:
            e.ignore()


def dark_palette(app):
    app.setStyle("Fusion")
    p = QPalette()
    p.setColor(QPalette.Window, QColor(45, 47, 51))
    p.setColor(QPalette.WindowText, C_TEXT)
    p.setColor(QPalette.Base, QColor(32, 34, 37))
    p.setColor(QPalette.AlternateBase, QColor(45, 47, 51))
    p.setColor(QPalette.Text, C_TEXT)
    p.setColor(QPalette.Button, QColor(55, 57, 62))
    p.setColor(QPalette.ButtonText, C_TEXT)
    p.setColor(QPalette.Highlight, C_SYNC.darker(120))
    p.setColor(QPalette.HighlightedText, QColor(20, 20, 20))
    p.setColor(QPalette.ToolTipBase, QColor(30, 30, 30))
    p.setColor(QPalette.ToolTipText, C_TEXT)
    app.setPalette(p)


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("Pulsar Scope")
    app.setDesktopFileName("pulsar-scope")
    dark_palette(app)
    w = Window()
    w.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
