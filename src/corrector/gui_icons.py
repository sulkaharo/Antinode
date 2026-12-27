"""The tab-bar glyphs, drawn straight to the ImGui draw list.

State-free like the widgets: each takes the draw list, the ImGui module, a centre and a
packed colour, and draws one glyph. Re-exported from gui_imgui (the tab table references them)
so nothing else changes. Part of splitting gui_imgui up.
"""
from __future__ import annotations


def _icon_remote(dl, imgui, cx, cy, col) -> None:
    """Two machines joined by a link."""
    dl.add_rect(imgui.ImVec2(cx - 11, cy - 8), imgui.ImVec2(cx - 3, cy + 2), col, 1.5, 1.4)
    dl.add_rect(imgui.ImVec2(cx + 3, cy - 2), imgui.ImVec2(cx + 11, cy + 8), col, 1.5, 1.4)
    dl.add_line(imgui.ImVec2(cx - 3, cy - 3), imgui.ImVec2(cx + 3, cy + 3), col, 1.6)
    dl.add_circle_filled(imgui.ImVec2(cx - 7, cy + 6), 1.6, col, 8)
    dl.add_circle_filled(imgui.ImVec2(cx + 7, cy - 6), 1.6, col, 8)


def _icon_routing(dl, imgui, cx, cy, col) -> None:
    """A routing matrix: two inputs fanning out to three outputs."""
    for i, y in enumerate((-6, 6)):
        dl.add_circle_filled(imgui.ImVec2(cx - 9, cy + y), 2.6, col, 12)
    for y in (-9, 0, 9):
        dl.add_circle_filled(imgui.ImVec2(cx + 9, cy + y), 2.6, col, 12)
        dl.add_line(imgui.ImVec2(cx - 9, cy - 6), imgui.ImVec2(cx + 9, cy + y), col, 1.2)
    dl.add_line(imgui.ImVec2(cx - 9, cy + 6), imgui.ImVec2(cx + 9, cy + 9), col, 1.2)


def _icon_measure(dl, imgui, cx, cy, col) -> None:
    """Microphone."""
    dl.add_rect_filled(imgui.ImVec2(cx - 5, cy - 12), imgui.ImVec2(cx + 5, cy + 2), col, 5.0)
    dl.add_line(imgui.ImVec2(cx, cy + 2), imgui.ImVec2(cx, cy + 9), col, 2.0)
    dl.add_line(imgui.ImVec2(cx - 6, cy + 9), imgui.ImVec2(cx + 6, cy + 9), col, 2.0)


def _icon_correct(dl, imgui, cx, cy, col) -> None:
    """EQ sliders - three faders at different positions."""
    for k, (dx, ky) in enumerate(((-8, -4), (0, 5), (8, -7))):
        x = cx + dx
        dl.add_line(imgui.ImVec2(x, cy - 11), imgui.ImVec2(x, cy + 11), col, 2.0)
        dl.add_circle_filled(imgui.ImVec2(x, cy + ky), 3.2, col, 16)


def _icon_playback(dl, imgui, cx, cy, col) -> None:
    """Play triangle."""
    dl.add_triangle_filled(imgui.ImVec2(cx - 6, cy - 9), imgui.ImVec2(cx - 6, cy + 9),
                           imgui.ImVec2(cx + 9, cy), col)


def _icon_diagnose(dl, imgui, cx, cy, col) -> None:
    """Magnifier - inspect the room."""
    dl.add_circle(imgui.ImVec2(cx - 3, cy - 3), 7.0, col, 20, 2.0)
    dl.add_line(imgui.ImVec2(cx + 2, cy + 2), imgui.ImVec2(cx + 9, cy + 9), col, 2.2)


def _icon_profiles(dl, imgui, cx, cy, col) -> None:
    """Stacked cards - the saved profile library."""
    dl.add_rect(imgui.ImVec2(cx - 8, cy - 8), imgui.ImVec2(cx + 4, cy + 3), col, 2.0, 1.6)
    dl.add_rect(imgui.ImVec2(cx - 4, cy - 3), imgui.ImVec2(cx + 8, cy + 8), col, 2.0, 1.6)


def _icon_suite(dl, imgui, cx, cy, col) -> None:
    """Checklist - the permutation matrix."""
    for i, dy in enumerate((-6, 0, 6)):
        dl.add_rect(imgui.ImVec2(cx - 9, cy + dy - 2), imgui.ImVec2(cx - 4, cy + dy + 3),
                    col, 1.0, 1.4)
        dl.add_line(imgui.ImVec2(cx - 1, cy + dy), imgui.ImVec2(cx + 9, cy + dy), col, 1.4)

