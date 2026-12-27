"""The desktop app's visual theme: the colour palette and the ImGui style.

Extracted from gui_imgui as the first, safest step of breaking that file up -- it depends only
on the ImGui module passed in, on nothing else in the app, and nothing here depends back on the
rest of the GUI. `PAL`, `_make_C`, `_u32` and `apply_theme` are re-exported from gui_imgui so
existing call sites (and the frame tests, which read `gui_imgui.PAL`) are unaffected.
"""
from __future__ import annotations

# ---- design tokens (from the Corrector.dc.html spec) ------------------------

_HEX = {
    "ink": "#0B0E11", "win": "#111418", "panel": "#181C22", "panel2": "#13171C",
    "plot": "#0E1216", "border": "#27303A", "border_soft": "#1E252D", "zero": "#39424A",
    "accent": "#2DD4BF", "accent_hi": "#5EEAD4", "accent_lo": "#14B8A6",
    "text": "#EAEEF2", "muted": "#828D99",
    "success": "#34D399", "warning": "#FBBF24", "danger": "#F87171",
    "meas": "#F87171", "corr": "#60A5FA", "target": "#8A939B",
    "L": "#60A5FA", "R": "#FBBF24", "LR": "#34D399",
    # Channel colours for a multichannel plot: eight hues that are distinct from EACH OTHER and from
    # LR, which the summed group always uses. The cycle used to be built from semantic palette names
    # ("success", "warning", "corr"...) and three of those pairs are the same hex -- and channel 2,
    # the subwoofer on a 2.1, came out #46C980, byte-identical to the FL+FR sum drawn beside it.
    # Reported as "the sub and FL+FR use colors that are very similar".
    "ch0": "#60A5FA", "ch1": "#FBBF24", "ch2": "#C084FC", "ch3": "#F87171",
    "ch4": "#2DD4BF", "ch5": "#FDE047", "ch6": "#FB7185", "ch7": "#94A3B8",
    "success_dim": "#142E24", "warning_dim": "#332B14", "danger_dim": "#331A1A",
}


def _rgb(h: str):
    h = h.lstrip("#")
    return (int(h[0:2], 16) / 255, int(h[2:4], 16) / 255, int(h[4:6], 16) / 255)


PAL = {k: _rgb(v) for k, v in _HEX.items()}


def _make_C(imgui):
    def C(name: str, a: float = 1.0):
        r, g, b = PAL[name]
        return imgui.ImVec4(r, g, b, a)
    return C


def _u32(imgui, C, name, a=1.0):
    return imgui.get_color_u32(C(name, a))


def apply_theme(imgui) -> None:
    C = _make_C(imgui)
    s = imgui.get_style()
    s.window_rounding = 0.0
    s.frame_rounding = 6.0
    s.child_rounding = 10.0
    s.popup_rounding = 8.0
    s.grab_rounding = 6.0
    s.scrollbar_rounding = 6.0
    s.tab_rounding = 6.0
    s.window_border_size = 0.0
    s.frame_border_size = 1.0
    s.child_border_size = 1.0
    s.window_padding = imgui.ImVec2(18, 16)
    s.frame_padding = imgui.ImVec2(12, 7)
    s.item_spacing = imgui.ImVec2(10, 8)
    s.item_inner_spacing = imgui.ImVec2(7, 6)
    s.scrollbar_size = 10.0
    s.grab_min_size = 12.0
    col = imgui.Col_
    setc = s.set_color_
    setc(col.window_bg, C("win"))
    setc(col.child_bg, C("panel"))
    setc(col.popup_bg, C("panel2"))
    setc(col.frame_bg, C("panel2"))
    setc(col.frame_bg_hovered, C("panel"))
    setc(col.border, C("border"))
    setc(col.separator, C("border_soft"))
    setc(col.text, C("text"))
    setc(col.text_disabled, C("muted"))
    setc(col.button, C("panel2"))
    setc(col.button_hovered, C("panel"))
    setc(col.button_active, C("border"))
    setc(col.check_mark, C("accent"))
    setc(col.slider_grab, C("accent"))
    setc(col.tab, C("panel2"))
    setc(col.tab_hovered, C("panel"))
    setc(col.tab_selected, C("win"))
