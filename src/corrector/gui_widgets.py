"""Reusable, state-free ImGui widgets for the desktop app: buttons, a section header, and the
rotary knob.

Part of splitting gui_imgui up. Everything here takes the ImGui module and the colour helper
`C` as arguments and touches no application state (`U`), so it has no dependency back on the
GUI -- only on gui_theme for the `_u32` colour cast. Re-exported from gui_imgui so the ~90 call
sites and the frame tests are unaffected.
"""
from __future__ import annotations

import math

from .gui_theme import _u32


def _primary(imgui, C, label, size=None):
    imgui.push_style_color(imgui.Col_.button, C("accent"))
    imgui.push_style_color(imgui.Col_.button_hovered, C("accent_hi"))
    imgui.push_style_color(imgui.Col_.button_active, C("accent_lo"))
    imgui.push_style_color(imgui.Col_.text, C("ink"))
    r = imgui.button(label, size or imgui.ImVec2(0, 0))
    imgui.pop_style_color(4)
    return r


def _secondary(imgui, C, label, size=None):
    imgui.push_style_color(imgui.Col_.button, imgui.ImVec4(0, 0, 0, 0))
    imgui.push_style_color(imgui.Col_.button_hovered, C("panel"))
    imgui.push_style_color(imgui.Col_.button_active, C("panel2"))
    r = imgui.button(label, size or imgui.ImVec2(0, 0))
    imgui.pop_style_color(3)
    return r


def _switch(imgui, C, label: str, value: bool) -> tuple[bool, bool]:
    """Modern vector pill toggle switch with safe checkbox fallback in headless tests."""
    _name = getattr(imgui, "__name__", None)
    if isinstance(_name, str) and _name.startswith("imgui_bundle"):
        val = bool(value)
        vis = label.split("##", 1)[0]
        p = imgui.get_cursor_screen_pos()
        w, h = 38.0, 20.0
        r = h * 0.5
        clicked = imgui.invisible_button(f"##tgl_{label}", imgui.ImVec2(w, h))
        hovered = imgui.is_item_hovered()
        if clicked:
            val = not val
        dl = imgui.get_window_draw_list()
        p2 = imgui.ImVec2(p.x + w, p.y + h)
        if val:
            track = _u32(imgui, C, "accent_hi" if hovered else "accent")
            border = _u32(imgui, C, "accent_hi")
        else:
            track = _u32(imgui, C, "zero" if hovered else "panel2")
            border = _u32(imgui, C, "muted" if hovered else "border")
        dl.add_rect_filled(p, p2, track, r)
        dl.add_rect(p, p2, border, r)
        kx = (p.x + w - r) if val else (p.x + r)
        dl.add_circle_filled(imgui.ImVec2(kx, p.y + r), r - 2.5,
                             _u32(imgui, C, "text"), 20)
        if vis:
            imgui.same_line(0.0, 8.0)
            imgui.text(vis)
        return clicked, val
    return imgui.checkbox(label, bool(value))


def _section(imgui, C, label) -> None:
    imgui.text_disabled(label.upper())
    imgui.same_line()
    dl = imgui.get_window_draw_list()
    p = imgui.get_cursor_screen_pos()
    avail = imgui.get_content_region_avail().x
    y = p.y + imgui.get_text_line_height() * 0.5
    dl.add_line(imgui.ImVec2(p.x, y), imgui.ImVec2(p.x + avail, y), _u32(imgui, C, "border"), 1.0)
    imgui.new_line()


def _arc(imgui, cx, cy, r, a0, a1, nseg=48):
    pts = []
    for j in range(nseg + 1):
        a = math.radians(a0 + (a1 - a0) * j / nseg)
        pts.append(imgui.ImVec2(cx + r * math.sin(a), cy - r * math.cos(a)))
    return pts


def _knob(imgui, C, label, value, vmin, vmax, size=104, default=None, readout="",
          caption="", editable=False):
    """A rotary control. Returns (changed, value).

    `default`, when given, is what a double-click returns to -- the only way back to exactly
    0.0 dB once a knob has been moved, which a mixer needs and a dragged control cannot
    otherwise offer. `caption` is a small label drawn above the knob. `readout` is a format
    string ("%.1f dB"); empty draws no number.

    `editable` renders the value as a real input box under the knob, so it can be clicked and
    typed -- the knob is for a quick sweep, the box for "exactly 2.5 ms", which a drag cannot
    hit. The format for the box is `readout`.

    Shift slows the drag by 4x. A gain trim and a 40 Hz-to-4 kHz sweep are the same gesture
    on the same widget otherwise, and they want very different sensitivities.
    """
    dl = imgui.get_window_draw_list()
    if caption:
        # Centered over the knob, above it. Drawn with the item cursor, not the draw list,
        # so it participates in layout and the knob lands below it.
        ts = imgui.calc_text_size(caption)
        cur = imgui.get_cursor_pos_x()
        imgui.set_cursor_pos_x(cur + max(0.0, (size - ts.x) / 2))
        imgui.text_disabled(caption)
        imgui.set_cursor_pos_x(cur)
    p = imgui.get_cursor_screen_pos()
    cx, cy, r = p.x + size / 2, p.y + size / 2, size * 0.40
    changed = False
    imgui.invisible_button(label, imgui.ImVec2(size, size))
    if imgui.is_item_active():
        dy = imgui.get_io().mouse_delta.y
        if dy:
            fine = 4.0 if imgui.get_io().key_shift else 1.0
            value = min(vmax, max(vmin, value - dy / (200.0 * fine) * (vmax - vmin)))
            changed = True
    if default is not None and imgui.is_item_hovered() and imgui.is_mouse_double_clicked(0):
        value, changed = min(vmax, max(vmin, default)), True
    frac = (value - vmin) / (vmax - vmin)
    dl.add_circle_filled(imgui.ImVec2(cx, cy), r - 3, _u32(imgui, C, "panel2"), 48)
    dl.add_circle(imgui.ImVec2(cx, cy), r - 3, _u32(imgui, C, "border"), 48, 1.0)
    for k in range(11):
        a = math.radians(-135 + k * 27)
        o = imgui.ImVec2(cx + (r + 3) * math.sin(a), cy - (r + 3) * math.cos(a))
        i2 = imgui.ImVec2(cx + (r - 1) * math.sin(a), cy - (r - 1) * math.cos(a))
        dl.add_line(o, i2, _u32(imgui, C, "muted", 0.45), 1.0)
    dl.add_polyline(_arc(imgui, cx, cy, r - 9, -135, 135), _u32(imgui, C, "border_soft"), 5.0, 0)
    va = -135 + frac * 270
    dl.add_polyline(_arc(imgui, cx, cy, r - 9, -135, va), _u32(imgui, C, "accent"), 5.0, 0)
    a = math.radians(va)
    dl.add_line(imgui.ImVec2(cx + 12 * math.sin(a), cy - 12 * math.cos(a)),
                imgui.ImVec2(cx + (r - 14) * math.sin(a), cy - (r - 14) * math.cos(a)),
                _u32(imgui, C, "text"), 3.0)
    dl.add_circle_filled(imgui.ImVec2(cx, cy), 7, _u32(imgui, C, "panel"), 24)
    dl.add_circle_filled(imgui.ImVec2(cx, cy), 2.6, _u32(imgui, C, "accent"), 16)
    if editable:
        # A real input box, so the number can be clicked and typed. Wider than the knob so
        # "0.00 ms" is not clipped to "0.00 m", and shifted left to stay centred under it.
        box = size + 24.0
        imgui.set_cursor_pos_x(imgui.get_cursor_pos_x() - 12.0)
        imgui.set_next_item_width(box)
        ch2, typed = imgui.input_float(f"{label}_v", value, 0.0, 0.0, readout or "%.2f")
        if ch2:
            value, changed = min(vmax, max(vmin, typed)), True
    elif readout:
        txt = readout % value
        ts = imgui.calc_text_size(txt)
        dl.add_text(imgui.ImVec2(cx - ts.x / 2, p.y + size - 2), _u32(imgui, C, "muted"), txt)
    return changed, value


def _reset_text_base_offset(imgui):
    """Clear the carried text-baseline offset. A group placed with same_line()
    after a framed widget (combo/input) inherits that widget's text-base offset,
    so its label renders ~frame-padding px LOWER than the first column's - every
    device column after the first drifts down. Zeroing it before the label puts
    all columns back on the same top line. Internal API, so guard it."""
    try:
        from imgui_bundle.imgui import internal as _ii
        _ii.get_current_window().dc.curr_line_text_base_offset = 0.0
    except Exception:
        pass


def _labeled_combo(imgui, label, current, items, width):
    # Wrap the label + combo as one vertical unit so same_line() aligns cleanly.
    imgui.begin_group()
    _reset_text_base_offset(imgui)
    imgui.text_disabled(label.upper())
    imgui.set_next_item_width(width)
    if items:
        changed, current = imgui.combo("##" + label, current, items)
    else:
        imgui.text_disabled("-")
        changed = False
    imgui.end_group()
    return changed, current


def _meter(imgui, C, db, height=70.0, width=14.0) -> None:
    """A vertical level meter, green through amber to red. -60..0 dBFS."""
    p = imgui.get_cursor_screen_pos()
    dl = imgui.get_window_draw_list()
    dl.add_rect_filled(p, imgui.ImVec2(p.x + width, p.y + height),
                       _u32(imgui, C, "ink"), 2.0)
    if db is not None and db > -100:
        frac = max(0.0, min(1.0, (db + 60.0) / 60.0))
        h = height * frac
        col = "danger" if db > -1.0 else "warning" if db > -6.0 else "success"
        dl.add_rect_filled(imgui.ImVec2(p.x, p.y + height - h),
                           imgui.ImVec2(p.x + width, p.y + height),
                           _u32(imgui, C, col), 2.0)
    dl.add_rect(p, imgui.ImVec2(p.x + width, p.y + height), _u32(imgui, C, "border"), 2.0)
    imgui.dummy(imgui.ImVec2(width, height))


def _strip_head(imgui, C, title, accent="accent") -> None:
    """The dark title bar at the top of a strip."""
    p = imgui.get_cursor_screen_pos()
    avail = imgui.get_content_region_avail().x
    dl = imgui.get_window_draw_list()
    dl.add_rect_filled(p, imgui.ImVec2(p.x + avail, p.y + 20), _u32(imgui, C, "ink"), 4.0)
    ts = imgui.calc_text_size(title)
    dl.add_text(imgui.ImVec2(p.x + max(3, (avail - ts.x) / 2), p.y + 3),
                _u32(imgui, C, accent), title)
    imgui.dummy(imgui.ImVec2(avail, 23))


def _short_dev(name: str) -> str:
    """A device name trimmed so it fits a channel strip's width.

    ASCII "..." rather than a real ellipsis: the GUI draws with Dear ImGui's built-in font, which
    stops at Latin-1, and every codepoint above it comes out as the fallback glyph -- a literal
    "?". That is what put a question mark on the end of every device name in the routing panel.
    """
    name = str(name)
    return name if len(name) <= 13 else name[:12] + "..."


def _bullet(imgui, text) -> None:
    """A bulleted line that WRAPS.

    imgui's own BulletText does not: it measures with CalcTextSize(wrap=false) and renders with no
    wrap width, so push_text_wrap_pos around it has no effect and a long line simply runs off the
    panel. That is what cut the level-check explanations off the side of the alignment wizard --
    exactly the messages that are long because they are explaining what to fix. Bullet() plus a
    wrapped Text() in a group hangs the continuation under the first line.
    """
    imgui.bullet()
    imgui.same_line()
    imgui.begin_group()
    imgui.push_text_wrap_pos(0.0)
    imgui.text_unformatted(str(text))
    imgui.pop_text_wrap_pos()
    imgui.end_group()


def _center_next(imgui, w) -> None:
    """Offset the cursor so the next item of width `w` is centred in the content region."""
    avail = imgui.get_content_region_avail().x
    if w < avail:
        imgui.set_cursor_pos_x(imgui.get_cursor_pos_x() + (avail - w) / 2.0)
