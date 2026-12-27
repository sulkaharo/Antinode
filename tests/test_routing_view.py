"""Drive the Routing view through a fake imgui, one frame at a time.

The gap this closes: every GUI test in this repository reads the source. That catches a lot,
but not the failure that has actually happened here more than once — a tab that compiles, has
balanced push/pop, passes every unit test, and then dies at runtime on a NameError or a
renamed attribute the moment someone clicks it. A real frame is the only thing that finds it,
and a real frame needs no GPU if the imgui calls go to a recorder instead.

The fake returns "nothing changed" for every widget, so a frame is a pure read of the model.
`collapsing_header` returns True deliberately, so the strip bodies — where most of the code
is — actually execute.

⚠️ This does NOT check layout, and it cannot see an imgui stack imbalance (the real library
asserts natively on that, with no Python traceback). `test_gui.py`'s AST walker covers the
second; nothing covers the first but looking.
"""
import contextlib
import os
import re
import sys
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))


def _gui_files():
    """Every gui module -- the Routing view and its helpers were split across gui_feat_routing
    and friends, so a static check must look at the whole package, not just gui_imgui."""
    import glob
    return sorted(glob.glob(os.path.join(ROOT, "src", "corrector", "gui*.py")))


def _find_fn(name):
    """The ast.FunctionDef for `name`, wherever in the gui package it now lives."""
    import ast
    for f in _gui_files():
        for n in ast.walk(ast.parse(open(f, encoding="utf-8").read())):
            if isinstance(n, ast.FunctionDef) and n.name == name:
                return n
    raise AssertionError(f"{name} not found anywhere in the gui package")


class V2:
    def __init__(self, x=0.0, y=0.0):
        self.x, self.y = float(x), float(y)


def _real_drawlist_signature(name):
    """(params, n_required) for a real ImDrawList method, from its pybind11 docstring.

    pybind11 writes the full typed signature into __doc__ --
    "path_stroke(self, col: int, thickness: float = 1.0, flags: int = 0) -> None" -- so the
    library itself is available as the reference, and the fake does not need a hand-written
    table that could be wrong in the same way the code is.
    """
    import re
    try:
        from imgui_bundle import imgui
        doc = getattr(imgui.ImDrawList, name).__doc__ or ""
    except Exception:
        return None
    m = re.match(rf"{name}\((.*?)\)\s*->", doc.split("\n")[0])
    if not m:
        return None
    params, required = [], 0
    for part in m.group(1).split(", "):
        if part.strip() == "self":
            continue
        nm, _, rest = part.partition(":")
        typ, _, dflt = rest.partition("=")
        params.append(typ.strip().rsplit(".", 1)[-1])
        if not dflt.strip():
            required += 1
    return params, required


class DrawList:
    """A draw list that checks calls against imgui's REAL signatures.

    A permissive stub accepted `path_stroke(col, 0, 2.6)` -- arguments in the wrong order --
    and the frame test passed while the app crashed on the first knob it drew. A fake that
    accepts anything only proves the code runs, not that it is calling the library correctly,
    which is most of what a drawing routine does.

    Type checking is deliberately loose except in the one direction that matters: an `int`
    parameter given a float is an error (that is exactly the bug above), while a `float`
    parameter given an int is fine, as it is in Python.
    """

    def __getattr__(self, name):
        def call(*a, **k):
            sig = _real_drawlist_signature(name)
            if sig is None:
                return None                    # not a real method, or no imgui installed
            params, required = sig
            if len(a) > len(params):
                raise TypeError(
                    f"ImDrawList.{name}() takes at most {len(params)} arguments, got {len(a)}")
            if len(a) + len(k) < required:
                raise TypeError(
                    f"ImDrawList.{name}() needs {required} arguments, got {len(a) + len(k)}")
            for i, (val, typ) in enumerate(zip(a, params)):
                if typ == "int" and isinstance(val, float):
                    raise TypeError(
                        f"ImDrawList.{name}() argument {i + 1} is {typ}, got float {val!r} "
                        f"- arguments in the wrong order?")
                if typ == "ImVec2" and not hasattr(val, "x"):
                    raise TypeError(
                        f"ImDrawList.{name}() argument {i + 1} is ImVec2, got {val!r}")
            return None
        return call


class Enum:
    """imgui's flag namespaces (WindowFlags_, Col_, ...). Any member is an int."""

    def __getattr__(self, name):
        return 1


class Spec:
    """A settable stand-in for implot's style/line-spec objects.

    The real ones are pybind11 structs whose attributes are assigned (`spec.line_color = ...`).
    Returning None for them made the fake raise AttributeError inside code that was perfectly
    correct -- a gap in the harness reported as a bug in the app.
    """

    def __init__(self):
        self.line_color = None
        self.fill_color = None
        self.marker = 0
        self.size = 1.0
        self.weight = 1.0

    def __getattr__(self, name):
        return 1.0

    def __setattr__(self, name, value):
        object.__setattr__(self, name, value)


class FakeImplot:
    """Records calls; begin_plot returns True so the plotting body runs. Enough for the PEQ
    response curve, which is the only implot the routing view draws."""

    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        if name.endswith("_") and name[0].isupper():
            return Enum()

        def call(*a, **k):
            self.calls.append(name)
            if name == "begin_plot":
                return True
            # Metrics are arithmetic operands at the call site: the spectrogram sizes its pixel grid
            # from get_plot_size().y, and None there is an AttributeError several frames from the
            # cause -- the same shape as the metrics guard in FakeImgui.
            if "size" in name or "limits" in name or "pos" in name:
                return V2(320, 180)
            # Anything that hands back a style/spec struct the caller then assigns into.
            if "spec" in name.lower() or "style" in name.lower():
                return Spec()
            # plot_line/plot_scatter reject a non-1D, non-contiguous or EMPTY array with
            # "The array must be 1D and contiguous" -- which the old permissive fake accepted
            # while the real implot crashed the Playback tab on an empty goniometer. Mirror it.
            if name.startswith("plot_"):
                import numpy as _np
                # A heatmap is 2-D by definition -- that is what a heatmap IS, and the real implot
                # takes it. Only the line/scatter family demands 1-D contiguous.
                want_dims = (2,) if name == "plot_heatmap" else (1,)
                for arg in a:
                    if isinstance(arg, _np.ndarray):
                        if (arg.ndim not in want_dims or not arg.flags["C_CONTIGUOUS"]
                                or arg.size == 0):
                            raise RuntimeError(
                                f"The array must be {want_dims[0]}D and contiguous "
                                f"(got {arg.ndim}D, size {arg.size})")
            return None
        return call


class IO:
    """imgui.get_io(): the mouse and keyboard state a widget reads mid-drag."""

    def __init__(self):
        self.mouse_delta = V2(0, 0)
        self.mouse_pos = V2(0, 0)
        self.key_shift = False
        self.key_ctrl = False
        self.delta_time = 1 / 60.0
        # The modal wizard sizes itself from this; without it a frame test of any tab that can open
        # one dies on an AttributeError from the harness rather than from the code under test.
        self.display_size = V2(1400, 900)


class Style:
    """imgui.get_style(): the spacing a layout reads to compute its own widths."""

    def __init__(self):
        self.item_spacing = V2(8, 4)
        self.frame_padding = V2(4, 3)
        self.window_padding = V2(8, 8)
        self.item_inner_spacing = V2(4, 4)
        self.scrollbar_size = 14.0


def _real_signatures(name: str):
    """Parameter lists for `imgui.<name>`, parsed from pybind11's own docstring. () if unknown.

    pybind11 gives every function `(*args, **kwargs)` to `inspect.signature`, so the real shape is
    only available as text in `__doc__` -- one line per overload:

        text_disabled(fmt: str) -> None
        slider_float(label: str, v: float, v_min: float, v_max: float,
                     format: str = '%.3f', flags: int = 0) -> tuple[bool, float]

    Returns a list of (required_count, total_count, keyword_names) -- one entry per overload. An
    unknown name yields (), which PERMITS the call: this validates what it can prove wrong, and a
    name imgui does not have is a different failure that the frame run itself will surface.
    """
    try:
        from imgui_bundle import imgui as _real
    except Exception:                                       # no GUI extra installed
        return ()
    fn = getattr(_real, name, None)
    doc = getattr(fn, "__doc__", None) or ""
    out = []
    for m in re.finditer(rf"^\s*(?:\d+\.\s*)?{re.escape(name)}\((.*?)\)\s*->", doc, re.M | re.S):
        params, depth, cur = [], 0, ""
        for chunk in m.group(1):
            if chunk in "[({":
                depth += 1
            elif chunk in "])}":
                depth -= 1
            if chunk == "," and depth == 0:
                params.append(cur); cur = ""
            else:
                cur += chunk
        if cur.strip():
            params.append(cur)
        params = [p.strip() for p in params if p.strip() and p.strip() not in ("*", "/")]
        if any(p.startswith("*") for p in params):          # genuinely variadic; nothing to check
            return ()
        names = [p.split(":")[0].split("=")[0].strip() for p in params]
        required = sum(1 for p in params if "=" not in p)
        out.append((required, len(params), names))
    return tuple(out)


def _check_signature(name: str, args, kwargs) -> None:
    """Raise TypeError if no overload of `imgui.<name>` could accept this call.

    The gap this closes: `FakeImgui.__getattr__` returned `def call(*a, **k)`, so ANY draw call
    with ANY arguments passed. Both the test below and AGENTS.md section 5 claimed the fakes
    "validate against the library's own pybind11 signatures" -- they did not, and a wrong-arity
    call sailed through the suite and crashed the app on launch. That is the exact class the frame
    tests exist for: a TypeError on a render path takes the whole window down.
    """
    sigs = _real_signatures(name)
    if not sigs:
        return
    for required, total, names in sigs:
        if len(args) > total:
            continue
        if any(k not in names for k in kwargs):
            continue
        if len({*names[:len(args)]} & set(kwargs)):         # same parameter given twice
            continue
        supplied = len(args) + len(kwargs)
        if supplied < required or supplied > total:
            continue
        return
    shapes = "; ".join(f"{name}({', '.join(n)})" for _r, _t, n in sigs)
    raise TypeError(
        f"imgui.{name}() called with {len(args)} positional and {sorted(kwargs)} keyword "
        f"argument(s), which no real overload accepts: {shapes}")


class FakeImgui:
    """Records calls; returns the shape each imgui function really returns.

    Widgets report "unchanged" so a frame cannot mutate the model — which makes an exception
    the only way this test can fail, and that is exactly what it is looking for.
    """

    #: Widgets returning (changed, value): the value must come back or the caller assigns
    #: None into the model and the next frame explodes somewhere unrelated.
    _PAIRED = ("checkbox", "input_text", "input_float", "input_int", "combo", "slider_float",
               "slider_int", "input_double", "radio_button", "color_edit3", "drag_float")
    _TRUE = ("collapsing_header", "begin_table", "begin_child", "begin_popup",
             "begin_tab_bar", "begin_tab_item", "button", "invisible_button", "selectable",
             "small_button", "menu_item", "tree_node")

    def __init__(self):
        self.calls = []
        #: Every string that reached a widget. The recorder used to keep call NAMES only, which
        #: proves a frame ran but not that it said anything -- a panel whose whole job is to
        #: display state passes a name-only check while rendering nothing at all.
        self.shown = []
        self.Col_ = type("Col_", (), {"plot_histogram": 0, "text": 1, "button": 2,
                                      "button_hovered": 3, "button_active": 4,
                                      "frame_bg": 5, "header": 6})
        self.ImVec2 = V2
        self.ImVec4 = lambda *a: tuple(a)
        self._io = IO()
        self._style = Style()

    def __getattr__(self, name):
        # Flag namespaces are attributes, not calls -- imgui.WindowFlags_.no_scrollbar. A
        # callable here fails as "function has no attribute", several lines from the cause.
        if name.endswith("_") and name[0].isupper():
            return Enum()
        if name == "get_io":
            return lambda: self._io
        if name == "get_style":
            return lambda: self._style

        def call(*a, **k):
            _check_signature(name, a, k)
            self.calls.append(name)
            self.shown.extend(x for x in a if isinstance(x, str))
            if name in self._PAIRED:
                # (changed, value) — value echoed back unchanged.
                return False, (a[1] if len(a) > 1 else None)
            if name in ("begin", "begin_popup_modal"):
                # (visible, open) -- the p_open overload the editor window uses. `open` True
                # so the window is never treated as closed by the frame under test.
                return True, True
            if name in self._TRUE:
                # True for containers so the body runs; True for buttons would fire every
                # action on every frame, so those are handled below.
                return name not in ("button", "invisible_button", "selectable",
                                    "small_button", "menu_item")
            if name == "get_cursor_screen_pos":
                return V2(0, 0)
            if name in ("get_cursor_pos_x", "get_cursor_pos_y"):
                return 0.0
            if name == "get_content_region_avail":
                return V2(900, 600)
            if name == "get_window_draw_list":
                return DrawList()
            if name in ("is_item_hovered", "is_item_clicked", "is_window_hovered"):
                return False
            if name == "calc_text_size":
                return V2(50, 14)
            if name == "get_color_u32":
                return 0xFFFFFFFF
            # Metrics are arithmetic operands at the call site, so None is not a survivable
            # default -- it fails as a TypeError several frames of logic away from the cause.
            if ("height" in name or "width" in name or "size" in name
                    or name.startswith("get_scroll") or name == "get_time"):
                return 14.0
            return None
        return call


def _C(name, alpha=None):
    """The colour lookup the views take, validating the name against the REAL palette.

    The app's own C() does `PAL[name]` and raises KeyError on an unknown colour. A fake that
    returned grey for any string hid exactly that: a view drawing with a colour name that
    does not exist passed every frame test and then crashed on launch. So this raises the
    same way the real one does.
    """
    from corrector.gui_imgui import PAL
    if name not in PAL:
        raise KeyError(f"no such palette colour {name!r}")
    return (0.5, 0.5, 0.5, 1.0 if alpha is None else alpha)


def _frame(fn, *args, implot=None):
    """Run one frame of a view function. Returns the imgui fake so calls can be inspected.

    implot defaults to a recording fake rather than None, so the PEQ response curve in the
    editor window actually runs instead of being skipped by the `if implot is not None`
    guard -- the guard exists for the app, not to let a test off.
    """
    from corrector import gui_imgui as g
    fake = FakeImgui()
    fn(fake, implot if implot is not None else FakeImplot(), _C, *args)
    return fake


def _setup(cfg, edit=None, devices=None, in_names=None, out_names=None):
    """Put the UI into a known state for a render test.

    Explicitly clears the device list unless one is given: _hw_autodetect reads it and will
    grow the config, so a device left behind by an earlier test silently changes what a later
    one renders -- which is what these tests did before this existed.
    """
    from corrector import gui_imgui as g
    from corrector.runtime import Transport
    g.U.hw, g.U.hw_edit, g.U.hw_note, g.U.hw_dirty = cfg, edit, "", False
    # Reset the per-instance routing state too, or an 8-output config from an earlier test
    # leaks into a later one when the file is run standalone (the suite runs each file in its
    # own process, so it did not see this).
    g.U.hw_host = ""
    g.U.hw_devices = devices or []
    g.U.remote_host = ""
    g.U.devices = devices or []
    g.U.in_names = in_names or []
    g.U.out_names = out_names or []
    g.U.pcap_sel = g.U.pout_sel = 0
    g.U.hw_detected = ""
    g.U.tport = Transport()
    return cfg


@contextlib.contextmanager
def _isolated_home(profiles=()):
    """A temp CORRECTOR_HOME, so a frame cannot read or write the developer's real config.

    It said exactly this before and did not do it: the body made a `TemporaryDirectory` and never
    set the variable, so every `with _isolated_home():` below was decorative. The frames read the
    developer's own ~/.corrector -- and `store._dir()` creates directories, so they could write to
    it too. Found 2026-08-29 while generalising the no-write-on-render guard, which needed real
    isolation to make its adopt path reachable at all.

    Two things that were wrong because of it. These render tests were machine-dependent: they
    exercised whichever profiles and measurements happened to be on one laptop, which is not what
    CI or another machine sees, so a green run here said nothing about a green run there. And a
    test written to protect the real config could modify it.

    `profiles` seeds profile directories, because several render paths gate whole blocks on
    `store.list_profiles()` being non-empty -- with an empty home those blocks never draw, and a
    frame test that renders nothing passes for the wrong reason.
    """
    import tempfile
    prev = os.environ.get("CORRECTOR_HOME")
    with tempfile.TemporaryDirectory() as d:
        os.environ["CORRECTOR_HOME"] = d
        for name in profiles:
            os.makedirs(os.path.join(d, "profiles", name), exist_ok=True)
        try:
            yield d
        finally:
            if prev is None:
                os.environ.pop("CORRECTOR_HOME", None)
            else:
                os.environ["CORRECTOR_HOME"] = prev


def _strip_count(fake) -> int:
    """Child windows minus the two structural containers: the left options panel and the
    mixer's own scrolling container. Everything else is a per-strip child."""
    return max(0, fake.calls.count("begin_child") - 2)


def test_routing_view_renders_a_default_config():
    from corrector import gui_imgui as g
    from corrector.hardware import HardwareConfig
    _setup(HardwareConfig.stereo())
    fake = _frame(g._tab_routing)
    # Horizontal patchbay renders one push_id row per output strip inside the mixer child.
    assert fake.calls.count("push_id") == 2, "expected two output rows in patchbay"
    assert fake.calls.count("begin_child") == fake.calls.count("end_child"), (
        "unbalanced child windows would assert inside the real imgui")


def test_routing_view_renders_every_strip_body():
    """Patchbay renders every logical speaker row including inline sends, DAC picker, trim & delay."""
    from corrector import gui_imgui as g
    from corrector.hardware import Crossover, HardwareConfig, PEQ, Send, Strip
    cfg = HardwareConfig.stereo()
    cfg.outputs = 3
    cfg.strips.append(Strip(out=2, name="Sofa shaker", role="tactile", source="manual",
                            sends=[Send(0, -6.0), Send(1, -6.0, invert=True)],
                            lowpass=Crossover(freq=80.0), gain_db=-3.0, delay_ms=8.0,
                            peq=[PEQ("Peaking", 45.0, 3.0, -5.0)], measure=False))
    _setup(cfg)
    fake = _frame(g._tab_routing)
    assert fake.calls.count("push_id") == 3, "three output speaker rows"
    assert "button" in fake.calls, "no send/filter/test buttons were drawn"
    assert "combo" in fake.calls, "no input/output channel pickers were drawn"


def test_a_frame_does_not_mutate_the_model():
    """Every widget reports "unchanged", so a frame must be a pure read. If this fails, some
    control writes to the config unconditionally and the view would fight the user's typing."""
    from corrector import gui_imgui as g
    from corrector.hardware import HardwareConfig
    cfg = HardwareConfig.stereo_with_sub(crossover=75.0)
    _setup(cfg)
    before = cfg.as_dict()
    _frame(g._tab_routing)
    assert cfg.as_dict() == before, "a no-op frame changed the configuration"
    assert g.U.hw_dirty is False, "a no-op frame marked the config dirty"


def test_the_editor_window_renders_with_a_response_curve():
    """The detail is a floating window now, not inline. It draws the PEQ table and the
    biquad response curve, so a frame with it open must exercise a real implot plot."""
    from corrector import gui_imgui as g
    from corrector.hardware import Crossover, HardwareConfig, PEQ
    cfg = HardwareConfig.stereo_with_sub(crossover=80.0)
    cfg.strips[2].source = "manual"
    cfg.strips[2].peq = [PEQ("Peaking", 45.0, 3.0, -5.0), PEQ("Lowshelf", 100.0, 0.7, 2.0)]
    cfg.strips[2].highpass = Crossover(freq=25.0)
    _setup(cfg, edit=2)
    implot = FakeImplot()
    fake = _frame(g._tab_routing, implot=implot)
    assert "begin" in fake.calls, "the editor window never opened"
    assert "begin_table" in fake.calls, "the PEQ table is missing"
    assert "plot_line" in implot.calls, "no response curve was drawn"
    g.U.hw_edit = None


def test_a_corrected_strip_shows_no_peq_curve():
    """A corrected output's manual PEQ is not applied, so the editor must say so and draw no
    curve rather than implying the bands do something."""
    from corrector import gui_imgui as g
    from corrector.hardware import HardwareConfig, PEQ
    cfg = HardwareConfig.stereo()          # both strips corrected by default
    cfg.strips[0].peq = [PEQ("Peaking", 100.0, 2.0, -6.0)]
    _setup(cfg, edit=0)
    implot = FakeImplot()
    _frame(g._tab_routing, implot=implot)
    assert "plot_line" not in implot.calls, "a corrected strip drew a PEQ curve"
    g.U.hw_edit = None


def test_routing_is_a_popup_not_per_input_buttons():
    """The redesign's point: at eight inputs a button per input broke the strip. The strip
    now carries ONE routing button that opens a popup listing the inputs."""
    from corrector import gui_imgui as g
    from corrector.hardware import HardwareConfig, Send, Strip
    cfg = HardwareConfig(inputs=8, outputs=2)
    cfg.strips = [Strip(out=0, sends=[Send(0)]), Strip(out=1, sends=[Send(1)])]
    _setup(cfg)
    fake = _frame(g._tab_routing)
    # Each output row carries one "+ Input" combo rather than 8 per-input buttons.
    assert fake.calls.count("push_id") == 2, fake.calls.count("push_id")
    # The strip button carries a compact summary, not a widget per input.
    assert g._route_summary(cfg, cfg.strips[0]) == "IN 1"
    cfg.strips[0].sends = [Send(i) for i in range(8)]
    assert g._route_summary(cfg, cfg.strips[0]) == "IN all"


def test_an_editor_for_a_removed_strip_closes_itself():
    """Shrinking the output count while a strip's window is open must not crash."""
    from corrector import gui_imgui as g
    from corrector.hardware import HardwareConfig
    _setup(HardwareConfig.stereo(), edit=7)           # no such output
    _frame(g._tab_routing)
    assert g.U.hw_edit is None


def test_the_invalid_config_path_renders():
    """The branch a user hits most while editing must not be the untested one."""
    from corrector import gui_imgui as g
    from corrector.hardware import HardwareConfig
    cfg = HardwareConfig.stereo()
    cfg.strips[1].sends = []                       # unrouted output
    cfg.strips[0].role = "nonsense"
    _setup(cfg)
    assert cfg.problems()
    _frame(g._tab_routing)                         # must not raise


def test_an_eight_by_eight_config_renders():
    """The hardware this is for. Eight open strips is also the worst case for the view."""
    from corrector import gui_imgui as g
    from corrector.hardware import Crossover, HardwareConfig, Send, Strip
    cfg = HardwareConfig(inputs=8, outputs=8)
    for i in range(8):
        cfg.strips.append(Strip(out=i, name=f"out {i}", source="manual",
                                sends=[Send(i)], highpass=Crossover(freq=100.0 * (i + 1))))
    _setup(cfg)
    fake = _frame(g._tab_routing)
    assert fake.calls.count("push_id") == 8, "eight output rows in 8x8 patchbay"


def test_every_colour_name_exists_in_the_palette():
    """C("bg") is a KeyError at draw time -- and a frame test only catches the colours on
    the code paths it happens to walk. This checks every C()/_u32() call statically, so a
    colour used in a branch no test enters is caught too."""
    import ast
    from corrector.gui_imgui import PAL
    bad = {}
    for f in _gui_files():                       # colours are used across every gui module now
        for node in ast.walk(ast.parse(open(f, encoding="utf-8").read())):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                    and node.func.id in ("C", "_u32")):
                for arg in node.args:
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                        if arg.value not in PAL:
                            bad.setdefault(arg.value, []).append((os.path.basename(f), node.lineno))
    assert not bad, f"colour names not in the palette: {bad}"


def test_meters_fill_remaining_space_not_a_magic_constant():
    """The scrollbar-per-strip bug was a hardcoded meter height (strip_h - 366) that guessed
    the controls' height wrong. The fix is to size the meter from the space actually left, so
    a control added later cannot silently push the strip past its bounds again."""
    import ast
    for fn_name in ("_output_strip", "_input_strip"):
        fn = _find_fn(fn_name)
        body = ast.dump(fn)
        assert "get_content_region_avail" in body, (
            f"{fn_name} sizes its meter from a guess, not the remaining space")
        assert "366" not in ast.unparse(fn), f"{fn_name} still has the magic 366"


def test_routing_shows_and_chooses_the_devices():
    """The banks are meaningless without the device they belong to. The Routing view must
    surface the capture and playback device pickers (shared with Playback) and name the
    input strips after the capture device rather than a bare "IN 1"."""
    from corrector import gui_imgui as g
    from corrector.hardware import HardwareConfig
    cfg = HardwareConfig.stereo()
    _setup(cfg, in_names=["BlackHole 2ch", "USB Mic"],
           out_names=["MacBook Pro Speakers", "USB DAC"])
    fake = _frame(g._tab_routing)
    # Two device combos in the header, plus whatever else. A combo is drawn only when the
    # list is non-empty, so their presence is the evidence the pickers rendered.
    assert fake.calls.count("combo") >= 2, "the device pickers are missing"
    # Long device names are trimmed to fit a strip; short ones pass through.
    trimmed = g._short_dev("MacBook Pro Speakers")
    # ASCII "...", not a real ellipsis: the built-in font stops at Latin-1 and drew U+2026 as its
    # fallback glyph, which is why every device name in the panel ended in a question mark.
    assert trimmed.endswith("...") and len(trimmed) <= 15, trimmed
    assert all(ord(c) <= 0xFF for c in trimmed), trimmed
    assert g._short_dev("USB DAC") == "USB DAC"


def test_a_device_change_resizes_the_banks():
    """An 8-channel interface should give eight output strips, not two -- picking the device
    is how you set the channel count, which is why typing it by hand is gone."""
    from corrector import gui_imgui as g
    from corrector.hardware import HardwareConfig
    cfg = HardwareConfig.stereo()
    g.U.hw = cfg
    g.U.hw_host = ""
    # Autodetect reads the CONFIGURED instance's devices (hw_devices), not the shared engine
    # list -- configuring the Mac must not show the Pi's cards.
    g.U.hw_devices = [{"index": 0, "name": "BlackHole 2ch", "in": 2, "out": 2},
                      {"index": 1, "name": "8ch interface", "in": 0, "out": 8}]
    # Selection lives in the config now (by device name), not a UI index.
    cfg.capture_device, cfg.playback_device = "BlackHole 2ch", "8ch interface"
    g._hw_autodetect(force=True)
    assert cfg.outputs == 8, "picking the 8-channel device did not resize the outputs"
    assert cfg.problems() == [], cfg.problems()


def test_live_panels_render_with_no_audio():
    """All four Playback panels must draw empty rather than being replaced by text.

    Swapping a plot for a line of text resizes the cell, so a momentary dropout made the whole
    2x2 grid vanish and come back -- and stopping playback removed the panels entirely. Each
    one is exercised here with no tap at all and with a tap that hears silence.
    """
    from corrector import gui_imgui as g

    class SilentTap:
        ch = 2

        def bands(self):
            return None

        def stereo(self, n=512):
            return None

    saved = g.U.spectrum
    try:
        for tap in (None, SilentTap()):
            g.U.spectrum = tap
            fake, implot = FakeImgui(), FakeImplot()
            sz = fake.ImVec2(300, 200)
            g._goniometer(implot, fake, _C, sz)
            g._spectrogram(implot, fake, _C, sz)
            g._waterfall(implot, fake, _C, sz, (-30.0, 6.0))
            assert implot.calls.count("begin_plot") >= 3, (
                f"a panel drew no plot with tap={tap!r}")
    finally:
        g.U.spectrum = saved


def test_empty_panels_never_call_plot_line_with_an_empty_array():
    """The Playback crash: with no signal the goniometer called plot_line on an empty array,
    which the real implot rejects ("must be 1D and contiguous") though the old fake did not.
    Every panel must survive the no-data frame now that they render at all times."""
    from corrector import gui_imgui as g
    saved = g.U.spectrum

    class SilentTap:
        ch = 2

        def bands(self):
            return None

        def stereo(self, n=512):
            return None

    try:
        for tap in (None, SilentTap()):
            g.U.spectrum = tap
            fake, implot = FakeImgui(), FakeImplot()
            sz = fake.ImVec2(300, 200)
            # These raise inside FakeImplot.plot_line if handed an empty/non-contiguous array.
            g._goniometer(implot, fake, _C, sz)
            g._spectrogram(implot, fake, _C, sz)
            g._waterfall(implot, fake, _C, sz, (-30.0, 6.0))
    finally:
        g.U.spectrum = saved


def test_the_playback_view_does_not_swap_panels_for_text():
    """The condition that was wrong: the whole grid lived inside `if U.spectrum:` with an
    else-branch of prose."""
    import ast
    import glob
    # _tab_playback lives in its feature module now; find the file that defines it.
    fn = None
    for f in glob.glob(os.path.join(ROOT, "src", "corrector", "gui*.py")):
        for n in ast.walk(ast.parse(open(f, encoding="utf-8").read())):
            if isinstance(n, ast.FunctionDef) and n.name == "_tab_playback":
                fn = n
    assert fn is not None, "_tab_playback not found anywhere in the gui package"
    body = ast.unparse(fn)
    assert "start playback to see the live spectrum" not in body, (
        "the panels are still replaced by text when nothing is playing")
    # The four cells must be drawn unconditionally, not inside a data-dependent branch.
    assert body.count("cell(") >= 4


def test_routing_can_target_another_instance():
    """The Pi's routing must be editable from the laptop. The view used to follow the audio
    engine silently, so making a Pi the engine left the laptop's own routing unreachable."""
    # HW_RT is in gui_core; the CONFIGURING label and combos moved to gui_feat_routing. Span the
    # whole gui package for the text checks (the _cards_worker AST is found via _find_fn).
    code = "\n".join(l for f in _gui_files() for l in open(f, encoding="utf-8").read().splitlines()
                     if not l.strip().startswith("#"))
    assert "def HW_RT(" in code, "there is no per-instance routing runtime"
    assert "U.hw_host" in code and "CONFIGURING" in code
    # Load and save must both follow it, or you read one machine and write another.
    assert "HW_RT().get_config()" in code and "HW_RT().put_config(" in code
    # Checked over the AST: "RT().get_config()" is a substring of "HW_RT().get_config()", so
    # the obvious text assertion matches the correct code and always fails.
    import ast
    # config + devices + cards are all fetched in one worker (_cards_worker) off the UI thread;
    # it, not _hw_load, must be the one that reads the config through HW_RT. (Now in
    # gui_feat_routing.)
    fn = _find_fn("_cards_worker")
    calls = [n.func.value.func.id for n in ast.walk(fn)
             if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
             and isinstance(n.func.value, ast.Call)
             and getattr(n.func.value.func, "id", "") in ("RT", "HW_RT")]
    assert calls and set(calls) == {"HW_RT"}, (
        f"_hw_load_worker reads the config from {set(calls)}, not the configured instance")


def test_routing_devices_come_from_the_configured_instance_not_the_engine():
    """The bug: with the Pi as the audio engine, configuring 'this computer' in Routing showed
    the Pi's devices, because the combos read the shared engine list. They must read the
    instance being configured (hw_devices)."""
    import ast
    body = ast.unparse(_find_fn("_tab_routing"))
    assert "hw_devs" in body and "U.hw_devices" in body, (
        "the routing device combos still read the shared engine device list")
    assert "in U.devices if d[" not in body, "still iterating the engine's U.devices"
    # And _cards_worker (which runs per configured instance) must populate hw_devices.
    assert "U.hw_devices" in ast.unparse(_find_fn("_cards_worker")), "hw_devices is never fetched"


def test_no_duplicate_top_level_functions():
    """Two defs with one name: the later silently replaces the earlier.

    This is not hypothetical. A `_knob` added for the mixer shadowed an existing one used by
    the Measure and Correct tabs, and the app crashed on launch -- in a tab nothing in this
    change had touched. Nothing else in the suite could see it, because from Python's point
    of view the file is perfectly valid.
    """
    import ast
    import collections
    for mod in ("gui_imgui.py", "runtime.py", "hardware.py", "remote.py"):
        tree = ast.parse(open(os.path.join(ROOT, "src", "corrector", mod), encoding="utf-8").read())
        names = [n.name for n in tree.body
                 if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
        dupes = {k: v for k, v in collections.Counter(names).items() if v > 1}
        assert not dupes, f"{mod} defines these more than once: {dupes}"


def test_draw_calls_match_the_real_imgui_signatures():
    """Every draw call in the routing view, checked against the library's own signatures.

    The frame harness runs the code; this makes running it mean something for the drawing,
    which is most of what these widgets do.
    """
    from corrector import gui_imgui as g
    from corrector.hardware import Crossover, HardwareConfig, PEQ, Send, Strip
    cfg = HardwareConfig.stereo_with_sub(crossover=80.0)
    cfg.strips[2].source = "manual"
    cfg.strips[2].peq = [PEQ("Peaking", 45.0, 3.0, -5.0)]
    _setup(cfg, edit=2)
    _frame(g._tab_routing)                     # raises if any draw call is malformed


def test_the_shared_knob_draws_correctly():
    """The widget that crashed. Exercised directly, with the real signatures enforced."""
    from corrector import gui_imgui as g
    fake = FakeImgui()
    ch, v = g._knob(fake, _C, "##k", 3.0, 0.0, 10.0, size=56.0, default=0.0,
                    readout="%.1f dB")
    assert not ch and v == 3.0
    # And at the size the other two tabs use.
    g._knob(FakeImgui(), _C, "##k2", 1.0, 0.5, 8.0)


def test_the_routing_tab_is_reachable():
    """A view nothing dispatches to is a view nobody can open."""
    import ast
    src = open(os.path.join(ROOT, "src", "corrector", "gui_imgui.py"), encoding="utf-8").read()
    tree = ast.parse(src)
    # Routing must be registered in the single tab table the frame dispatches through
    # (_tab_defs). Checking the table, not a hardcoded index, so reordering can't orphan it.
    tabdefs = next((n for n in ast.walk(tree)
                    if isinstance(n, ast.FunctionDef) and n.name == "_tab_defs"), None)
    assert tabdefs is not None, "no _tab_defs table for the frame to dispatch through"
    body = ast.unparse(tabdefs)              # note: unparse normalises quotes to single
    assert "Routing" in body and "_tab_routing" in body, "routing tab not in the table"
    from corrector import gui_imgui as g
    names = [t[0] for t in g._tab_defs()]
    assert names == ["Play", "Profiles", "Measure", "Routing", "Diagnose"], names
    # The pieces the routing tab draws must be REACHABLE from gui_imgui -- whether defined here
    # or re-exported from an extracted module (_knob is in gui_widgets, _icon_routing in
    # gui_icons). Check the module namespace, not only the AST, so the split does not read as a
    # missing widget.
    from corrector import gui_imgui as g
    for nm in ("_tab_routing", "_input_strip", "_output_strip", "_editor_window", "_peq_editor",
               "_route_popup", "_crossover_row", "_knob", "_meter", "_icon_routing"):
        assert hasattr(g, nm), f"routing tab needs {nm} and it is not reachable from gui_imgui"


def test_input_strip_labels_from_the_configured_instance_not_the_local_list():
    """Routing configures a specific machine; the IN strip must name THAT machine's capture
    device (U.hw_devices), not the shared local engine list -- which showed the laptop's mic
    while the Pi was selected -- and it must prefer the receiver label over the loopback name."""
    from corrector import gui_imgui as g
    from corrector.hardware import HardwareConfig
    saved = (g.U.hw_devices, g.U.hw, g.U.in_names)
    try:
        g.U.in_names = ["MacBook Pro Microphone"]        # the local list must NOT win
        g.U.hw_devices = [
            {"index": 0, "name": "Loopback: PCM (hw:2,1)", "in": 2, "out": 0,
             "source_label": "AirPlay", "source_device": "plughw:Loopback,1,0"},
            {"index": 1, "name": "USB HIFI Audio: Audio (hw:3,0)", "in": 2, "out": 2}]
        cfg = HardwareConfig.stereo()
        g.U.hw = cfg
        cfg.capture_device = "plughw:Loopback,1,0"       # the AirPlay source, by its ALSA string
        assert g._hw_input_name() == "AirPlay", "must show the receiver label from hw_devices"
        cfg.capture_device = "USB HIFI Audio: Audio (hw:3,0)"
        assert g._hw_input_name() == "USB HIFI Audio: Audio (hw:3,0)"
        g.U.hw_devices = None                            # not scanned yet
        assert g._hw_input_name() == "", "blank until the configured instance's scan arrives"
    finally:
        g.U.hw_devices, g.U.hw, g.U.in_names = saved


def test_a_non_acoustic_role_cannot_stay_corrected():
    """Changing a role to tactile must also drop correction and measurement, rather than
    leaving a config the validator will refuse and making the user work out why."""
    from corrector import gui_imgui as g
    from corrector.hardware import HardwareConfig
    cfg = HardwareConfig.stereo()
    cfg.strips[0].role = "tactile"                 # as the combo would leave it
    cfg.strips[0].source = "corrected"
    cfg.strips[0].measure = True
    _setup(cfg)
    _frame(g._tab_routing)
    # Enforced by the model, not by whichever screen happens to be open: the same must hold
    # for a config loaded from disk or arriving over HTTP.
    assert cfg.strips[0].measure is False, "a tactile output must not take part in sweeps"
    assert cfg.strips[0].source == "manual"


def test_the_knob_can_be_typed_into_and_has_a_caption():
    """A dragged knob cannot land on exactly 2.5 ms, so the value is also an editable box.

    The box clamps what is typed to the knob's range, and a caption labels it -- both things
    the mixer needed and the bare knob did not have.
    """
    from corrector import gui_imgui as g

    class Typed(FakeImgui):
        def __init__(self, typed):
            super().__init__()
            self._typed = typed

        def __getattr__(self, name):
            if name == "input_float":
                return lambda *a, **k: (True, self._typed)
            return super().__getattr__(name)

    ch, v = g._knob(Typed(2.5), _C, "##d", 0.0, 0.0, 50.0, editable=True, readout="%.2f ms",
                    caption="DELAY")
    assert ch and v == 2.5, (ch, v)
    # Typing beyond the range is clamped, not accepted.
    _, v = g._knob(Typed(999.0), _C, "##d", 0.0, 0.0, 50.0, editable=True)
    assert v == 50.0
    _, v = g._knob(Typed(-999.0), _C, "##d", 0.0, 0.0, 50.0, editable=True)
    assert v == 0.0


def test_the_editor_draws_a_crossover_curve():
    """A dedicated plot of the configured crossover -- high-pass, low-pass and their sum."""
    from corrector import gui_imgui as g
    from corrector.hardware import Crossover, HardwareConfig
    cfg = HardwareConfig.stereo()
    cfg.strips[0].source = "manual"
    cfg.strips[0].highpass = Crossover(freq=100.0, order=4, type="Butterworth")
    cfg.strips[0].lowpass = Crossover(freq=3000.0, order=4, type="LinkwitzRiley")
    _setup(cfg, edit=0)
    implot = FakeImplot()
    _frame(g._tab_routing, implot=implot)
    labels = [c for c in implot.calls if c == "plot_line"]
    # high-pass + low-pass + sum, plus the PEQ curve = at least 3 crossover lines.
    assert len(labels) >= 3, f"crossover curve not drawn ({len(labels)} lines)"


def test_the_knob_responds_to_a_drag_and_clamps():
    """The knob is drawn, not composed from widgets, so nothing else proves it works.

    Vertical drag only: the horizontal axis is ignored so a slightly diagonal drag does not
    fight the user.
    """
    from corrector import gui_imgui as g

    class Dragging(FakeImgui):
        def __init__(self, dy, active=True):
            super().__init__()
            self._io.mouse_delta = V2(40, dy)      # a big x, to prove it is ignored
            self._active = active

        def __getattr__(self, name):
            if name == "is_item_active":
                return lambda *a, **k: self._active
            return super().__getattr__(name)

    ch, v = g._knob(Dragging(-30), _C, "k", 0.0, -30.0, 12.0)
    assert ch and v > 0.0, (ch, v)                 # dragging up raises it
    ch, v = g._knob(Dragging(30), _C, "k", 0.0, -30.0, 12.0)
    assert ch and v < 0.0, (ch, v)
    # Clamped at both ends, or a long drag walks the value off the scale.
    _, v = g._knob(Dragging(-100000), _C, "k", 0.0, -30.0, 12.0)
    assert v == 12.0
    _, v = g._knob(Dragging(100000), _C, "k", 0.0, -30.0, 12.0)
    assert v == -30.0
    # Not being dragged means not changing.
    ch, v = g._knob(Dragging(-30, active=False), _C, "k", 3.0, -30.0, 12.0)
    assert not ch and v == 3.0


def test_channel_counts_come_from_the_devices():
    """Making someone type "8" next to a device that has just reported eight outputs is
    asking for a number we already hold."""
    from corrector import gui_imgui as g
    from corrector.hardware import HardwareConfig
    g.U.hw = HardwareConfig.stereo()
    g.U.hw_host = ""
    g.U.hw_devices = [{"index": 0, "name": "8x8 HAT", "in": 8, "out": 8}]
    g.U.hw.capture_device = g.U.hw.playback_device = "8x8 HAT"   # a chosen device, by name
    g._hw_autodetect()
    assert g.U.hw.inputs == 8 and g.U.hw.outputs == 8
    assert len(g.U.hw.strips) == 8
    assert g.U.hw.problems() == [], g.U.hw.problems()


def test_autodetect_grows_but_does_not_silently_shrink():
    """Unplugging an interface must not delete configured strips behind the user's back."""
    from corrector import gui_imgui as g
    from corrector.hardware import HardwareConfig
    g.U.hw = HardwareConfig.stereo()
    g.U.hw_host = ""
    g.U.hw_devices = [{"index": 0, "name": "big", "in": 8, "out": 8}]
    g.U.hw.capture_device = g.U.hw.playback_device = "big"
    g._hw_autodetect()
    assert g.U.hw.outputs == 8
    g.U.hw.strips[5].name = "carefully configured"
    g.U.hw_devices = [{"index": 0, "name": "big", "in": 2, "out": 2}]
    g._hw_autodetect()
    assert g.U.hw.outputs == 8, "an unplugged device silently deleted six strips"
    assert g.U.hw.strip(5).name == "carefully configured"
    # Explicitly asking for it does shrink.
    g._hw_autodetect(force=True)
    assert g.U.hw.outputs == 2


def test_autodetect_ignores_devices_when_nothing_is_selected():
    """The AirPlay "32 channels" regression: on the Pi the first input device is the loopback
    write half (32 ch), and a "size from the first device" fallback grew the routing to 32
    input strips every frame (autodetect only grows). With no device chosen, autodetect must
    leave the count alone -- the layout or the default owns it."""
    from corrector import gui_imgui as g
    from corrector.hardware import HardwareConfig
    g.U.hw = HardwareConfig.stereo()                 # 2 in / 2 out
    g.U.hw_host = ""
    g.U.hw.capture_device = g.U.hw.playback_device = ""   # nothing chosen
    g.U.hw_devices = [{"index": 0, "name": "Loopback (hw:2,0)", "in": 32, "out": 2},
                      {"index": 1, "name": "USB DAC", "in": 2, "out": 2}]
    g._hw_autodetect()
    assert g.U.hw.inputs == 2, "autodetect grew inputs from an unselected 32-ch loopback"


def test_per_channel_meters_read_per_channel_levels():
    """The engine always reported these as lists; every call site collapsed them with max(),
    which is fine for one VU meter and useless for a mixer."""
    from corrector import gui_imgui as g
    from corrector.hardware import HardwareConfig
    from corrector.runtime import Transport
    _setup(HardwareConfig.stereo())
    g.U.tport = Transport(running="corrected", capture_rms=[-20.0, -35.0],
                          playback_peak=[-6.0, -12.0])
    _frame(g._tab_routing)          # must not raise on indexing per channel
    t = Transport(capture_rms=[-20.0, -35.0], playback_peak=[-6.0, -12.0])
    assert t.capture_rms[1] == -35.0 and t.playback_peak[0] == -6.0
    # Fewer levels than strips (an engine that is not running) must not index out of range.
    g.U.tport = Transport()
    _frame(g._tab_routing)


def test_resize_adds_and_removes_strips():
    from corrector import gui_imgui as g
    from corrector.hardware import HardwareConfig
    g.U.hw = HardwareConfig.stereo()
    g._hw_resize(8)
    assert len(g.U.hw.strips) == 8
    assert [s.out for s in g.U.hw.strips] == list(range(8))
    assert all(s.sends for s in g.U.hw.strips), "a new output with no routing is invalid"
    g._hw_resize(2)
    assert [s.out for s in g.U.hw.strips] == [0, 1]
    assert g.U.hw.problems() == [], g.U.hw.problems()


def test_load_falls_back_when_the_runtime_will_not_answer():
    """An unreachable host must leave a usable view, not an empty one."""
    from corrector import gui_imgui as g, gui_workers as w
    # HW_RT, not RT: the routing view follows the instance being CONFIGURED, which is
    # independent of the one driving the speakers. Patched on `gui_workers`, which is where
    # `_hw_load` lives and therefore which binding it reads.
    real = w.HW_RT
    w.HW_RT = lambda: (_ for _ in ()).throw(OSError("host is down"))
    try:
        g.U.hw = None
        w._hw_load(force=True)
    finally:
        w.HW_RT = real
    assert g.U.hw is not None and g.U.hw.outputs == 2
    assert "could not read" in g.U.hw_note


class ArgImgui(FakeImgui):
    """FakeImgui that also keeps each call's arguments, for asserting WHICH widgets were drawn."""

    def __init__(self):
        super().__init__()
        self.args = []

    def __getattr__(self, name):
        inner = super().__getattr__(name)
        if not callable(inner):
            return inner

        def call(*a, **k):
            self.args.append((name, a))
            return inner(*a, **k)
        return call


def _dev_frame(multi_device, cards, hw_devices, cfg):
    """One routing frame against a target that either can or cannot drive several cards."""
    from corrector import gui_imgui as g
    _setup(cfg, devices=hw_devices)
    g.U.hw_devices = hw_devices
    g.U.cards = {"multi_device": multi_device, "cards": cards}
    fake = ArgImgui()
    with _isolated_home():
        g._tab_routing(fake, FakeImplot(), _C)
    return fake


def test_the_output_device_ui_follows_the_target_platform():
    """Several cards at once is a Linux-only capability here -- each extra card is an extra clock
    and so an extra engine, held together by the loopback tee and the per-card engine group. So the
    panel offers ticks on Linux and ONE picker elsewhere, rather than a column of checkboxes where
    ticking a second one could only produce a config the target cannot run. The platform comes from
    the TARGET (`cards().multi_device` is the remote's own IS_LINUX), so a Mac configuring the Pi still
    gets the Pi's UI.
    """
    from corrector.hardware import HardwareConfig
    cards = [{"id": "Audio", "name": "Feixiang USB HIFI Audio", "out": 2, "in": 0},
             {"id": "Audio_1", "name": "C-Media USB Audio", "out": 2, "in": 0}]
    devs = [{"index": 0, "name": "MacBook Pro Speakers", "in": 0, "out": 2},
            {"index": 1, "name": "USB DAC", "in": 0, "out": 8}]

    linux = _dev_frame(True, cards, [], HardwareConfig.stereo())
    ticks = [a for n, a in linux.args if n == "checkbox" and a and "devuse" in str(a[0])]
    assert len(ticks) == 2, "a Linux target ticks each card it can drive"
    assert not [a for n, a in linux.args if n == "combo" and a and "Output device" in str(a[0])]

    mac = _dev_frame(False, [], devs, HardwareConfig.stereo())
    assert not [a for n, a in mac.args if n == "checkbox" and a and "devuse" in str(a[0])], \
        "macOS cannot run an engine per card, so there is nothing to tick"
    picker = [a for n, a in mac.args if n == "combo" and a and "Output device" in str(a[0])]
    assert len(picker) == 1, "macOS picks one output device"
    assert any("USB DAC" in str(x) for x in picker[0]), picker[0]


def test_picking_a_single_output_device_moves_the_strips_with_it():
    """The device pickers on the strips only offer channels of ticked devices, so switching the one
    device would otherwise silently unassign every output. Channels that fit follow the move; ones
    past the new device's width are dropped, because pointing at channel 5 of a stereo card is how
    CamillaDSP fails to start with "invalid source channel"."""
    from corrector import gui_feat_routing as r
    from corrector.hardware import HardwareConfig, Send, Strip
    cfg = HardwareConfig(inputs=2, outputs=3, strips=[
        Strip(out=0, name="FL", sends=[Send(input=0)], device="Old DAC", device_channel=0),
        Strip(out=1, name="FR", sends=[Send(input=1)], device="Old DAC", device_channel=1),
        Strip(out=2, name="SUB", sends=[Send(input=0)], device="Old DAC", device_channel=4)])
    playable = [{"id": "Stereo DAC", "name": "Stereo DAC", "out": 2, "in": 0}]

    class Picks(FakeImgui):
        def combo(self, *a, **k):
            self.calls.append("combo")
            return True, 1                      # choose the first real entry, past "(none)"

    r._one_device(Picks(), _C, cfg, playable)
    assert cfg.output_devices() == ["Stereo DAC"]
    assert [(s.device, s.device_channel) for s in cfg.strips] == [
        ("Stereo DAC", 0), ("Stereo DAC", 1), ("", 0)], "channel 5 does not exist on a stereo card"
    assert cfg.device_use.get("Stereo DAC") is True


def test_both_device_lists_call_the_same_card_the_same_thing():
    """The capture picker and the output panel are separate enumerations of one machine's
    hardware: PortAudio devices ("USB HIFI Audio: Audio (hw:3,0)") and ALSA cards ("Feixiang USB
    HIFI Audio", renamed "Mains"). They printed different names for the same USB box with nothing
    on screen linking them. PortAudio's ALSA names end in the card index they opened, and
    list_cards reports that index, so the two are joined on it."""
    from corrector import gui_imgui as g
    from corrector.hardware import HardwareConfig
    saved = g.U.cards
    try:
        g.U.cards = {"multi_device": True, "cards": [
            {"id": "Loopback", "index": 2, "name": "Loopback 1", "out": 2, "in": 2},
            {"id": "Audio", "index": 3, "out": 2, "in": 2,
             "name": "Feixiang USB HIFI Audio at usb-xhci-hcd.1-2, high speed"}]}
        cfg = HardwareConfig.stereo()
        # With no name of your own, the card's own name -- minus the bus suffix.
        assert g.device_card_name("USB HIFI Audio: Audio (hw:3,0)") == "Feixiang USB HIFI Audio"
        # With one, YOUR name, exactly as the output panel shows it.
        cfg.device_names["hw:Audio"] = "Mains"
        assert g.device_card_name("USB HIFI Audio: Audio (hw:3,0)", cfg) == "Mains"
        assert g.device_card_name("Loopback: PCM (hw:2,1)", cfg) == "Loopback 1"
        # No card behind it (a named PCM, or a non-ALSA platform): the caller keeps its own name.
        assert g.device_card_name("antinode_out", cfg) == ""
        assert g.device_card_name("MacBook Pro Speakers", cfg) == ""
        assert g.device_card_name("Ghost (hw:9,0)", cfg) == "", "an index no card claims"
    finally:
        g.U.cards = saved


def test_the_output_devices_panel_is_not_folded_away():
    """It is the only place that says where sound comes out, so it cannot open closed -- and with
    the device picker that used to sit above it gone, there is nothing left for a fold to reveal."""
    import inspect

    from corrector import gui_feat_routing as r
    src = inspect.getsource(r._output_devices)
    assert "collapsing_header" not in src, "the output devices are behind a twisty again"
    assert "OUTPUT DEVICES" in src, "the section still needs a heading"


def test_facts_about_the_playback_host_do_not_come_from_the_open_tab():
    """Reported three times in one session: a 2.1 appliance measured as 2.0, playback built from the
    Mac's routing while the Pi was the engine, and the Measure tab showing "2.0" before a 2.1 sweep.

    All the same shape -- U.n_channels, U.layout and U.hw follow whichever instance the Routing tab
    has open, and whose speakers are being driven is not a function of what is on screen. gui_core
    owns the answer (engine_routing), beside RT()/REC()/HW_RT() which own the same question for
    runtimes, and acting code asks it instead of reading the widgets.
    """
    import ast
    import inspect

    from corrector import gui_core, gui_feat_measure, gui_imgui

    # The accessor prefers the tab ONLY when the tab is the engine's own machine -- that case is what
    # makes "edit the crossover and press play" work, and it is not a guess.
    src = inspect.getsource(gui_core.engine_routing)
    assert "hw_host" in src and "remote_host" in src and "RT().get_config()" in src
    assert "cached_ok" in src, "render paths must not make a network call per frame"

    # The paths that act on the player go through it.
    for fn in (gui_imgui._camilla_worker, gui_imgui._capture_worker, gui_imgui._test_worker):
        body = inspect.getsource(fn)
        assert "engine_routing(" in body or "engine_out_channels(" in body \
            or "_engine_out_channels(" in body, f"{fn.__name__} still decides from the UI"

    # ...and the tab that DISPLAYS the setup about to be measured shows the engine's.
    shown = inspect.getsource(gui_feat_measure._measure_devices)
    assert "engine_routing(cached_ok=True)" in shown, "the Measure tab must show the host's setup"

    # The playback build must not read U.hw directly any more -- that is the bug, not a shortcut.
    play = inspect.getsource(gui_imgui._camilla_worker)
    tree = ast.parse(play.strip())
    reads = {n.attr for n in ast.walk(tree)
             if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id == "U"}
    assert "hw" not in reads, "playback is built from engine_routing(), not from the open tab"


@pytest.mark.slow
def test_every_tab_renders_a_frame():
    """A frame of each tab, which is the cheapest possible guard against the crash class that put the
    Measure tab down: `int(_lay.channels)` where `channels` is the ((label, role), ...) tuple, not a
    count. A TypeError on the render path takes the whole window with it, and no unit test of the
    surrounding logic sees it -- only actually drawing does.

    Several tabs had frame tests already; Measure, Correct and Diagnose did not, which is why this
    one shipped.
    """
    from corrector import gui_imgui as g
    from corrector.hardware import Crossover, HardwareConfig, Send, Strip

    pi = HardwareConfig(inputs=2, outputs=3, strips=[
        Strip(out=0, name="FL", sends=[Send(input=0)], device="hw:Audio", device_channel=0),
        Strip(out=1, name="FR", sends=[Send(input=1)], device="hw:Audio", device_channel=1),
        Strip(out=2, name="Sub", sends=[Send(input=0)], device="hw:Audio_1", device_channel=0,
              lowpass=Crossover(freq=80.0, order=4))]).normalise()
    tabs = [(name, fn) for name, _icon, fn, _t in g._tab_defs()]
    assert len(tabs) >= 5, tabs

    saved = (g.U.hw, g.U.hw_host, g.U.remote_host, g.U.layout, g.U.engine_hw, g.U.n_channels,
             g.U.in_names, g.U.out_names)
    try:
        # The state that broke it: the tab showing a 2.0 while the playback host is a 2.1, so the
        # named layout and the engine's output count disagree.
        # 127.0.0.1:9 -- an IP literal, so no name is ever resolved, on a port nothing listens on,
        # so the connection is REFUSED immediately. A unit test about layout must not depend on how
        # the network answers, and the two obvious alternatives both cost seconds each: `pi.local`
        # blocks about five on an mDNS lookup for a name that does not exist, and an unroutable
        # address like TEST-NET-1 is worse -- it black-holes, so every call waits out the full
        # connect timeout instead. Refused-at-once is the only fast "there is nothing there".
        for label, engine_hw, remote, layout in (("tab 2.0 / host 2.1", pi, "127.0.0.1:9", "2.0"),
                                                 ("all local", None, "", "2.0"),
                                                 ("host unknown yet", None, "127.0.0.1:9", "2.1")):
            _setup(HardwareConfig.stereo(), in_names=["Umik-1"], out_names=["Speakers"])
            g.U.hw_host, g.U.remote_host = "", remote
            g.U.layout, g.U.engine_hw = layout, engine_hw
            for name, fn in tabs:
                with _isolated_home():
                    try:
                        _frame(fn)
                    except Exception as e:                      # noqa: BLE001 - report which tab
                        raise AssertionError(
                            f"the {name} tab died rendering ({label}): "
                            f"{type(e).__name__}: {e}") from e
    finally:
        (g.U.hw, g.U.hw_host, g.U.remote_host, g.U.layout, g.U.engine_hw, g.U.n_channels,
         g.U.in_names, g.U.out_names) = saved


def test_measure_has_no_output_device_picker():
    """Reported: "the Measure tab output device pulldown has different device list than the Routing
    tab ... it's still listing antinode_out and one of the USB DACs is missing + it doesn't use the
    same names".

    All true, and the fix is not to sync the lists. Which speakers a sweep comes out of is the
    routing's answer and only the routing's -- on a system with more than one output device, and this
    appliance drives its mains and its sub from separate cards, "the output device" is not a thing
    that exists. The picker also read PortAudio's enumeration of the DESKTOP while the routing names
    cards on the machine that plays, which is why the lists and the names disagreed.
    """
    import inspect

    from corrector import gui_feat_measure as m
    from corrector.hardware import Crossover, HardwareConfig, Send, Strip

    src = inspect.getsource(m._measure_devices)
    assert "U.out_names" not in src and "U.out_sel" not in src, (
        "the Measure tab must not pick an output device")
    assert "engine_routing(" in src, "it shows what the ROUTING resolved to"

    pi = HardwareConfig(inputs=2, outputs=3, strips=[
        Strip(out=0, name="FL", sends=[Send(input=0)], device="hw:Audio", device_channel=0),
        Strip(out=1, name="FR", sends=[Send(input=1)], device="hw:Audio", device_channel=1),
        Strip(out=2, name="Sub", sends=[Send(input=0)], device="hw:Audio_1", device_channel=1,
              lowpass=Crossover(freq=80.0, order=4))]).normalise()
    pi.device_names["hw:Audio"] = "Mains"
    pi.device_names["hw:Audio_1"] = "Sub amp"

    class Cap(FakeImgui):
        def __init__(self):
            super().__init__()
            self.said = []

        def __getattr__(self, name):
            inner = super().__getattr__(name)
            if (name.endswith("_") and name[0].isupper()) or name in ("get_io", "get_style"):
                return inner

            def call(*a, **k):
                if name in ("text", "text_disabled", "text_colored") and a:
                    self.said.append(str(a[-1]))
                if name == "combo" and a:
                    self.said.append(f"[combo] {a[0]}")
                return inner(*a, **k)
            return call

    from corrector import gui_imgui as g
    saved = (g.U.hw_host, g.U.remote_host, g.U.engine_hw)
    try:
        _setup(HardwareConfig.stereo(), in_names=["Umik-1"],
               out_names=["Speakers", "antinode_out"])
        g.U.hw_host, g.U.remote_host, g.U.engine_hw = "", "127.0.0.1:9", pi
        f = Cap()
        with _isolated_home():
            g._tab_measure(f, FakeImplot(), _C)
        # It names BOTH cards, by the names given in Routing, with their channel counts.
        assert "Mains  (2 channels)" in f.said and "Sub amp  (1 channel)" in f.said, f.said[:20]
        # ...and offers no output combo, so the desktop's own device list cannot leak in.
        assert not [t for t in f.said if t.startswith("[combo]") and "utput" in t]
        assert "antinode_out" not in " ".join(f.said)
    finally:
        g.U.hw_host, g.U.remote_host, g.U.engine_hw = saved


def test_the_routing_meters_follow_the_instance_being_EDITED_not_the_one_playing():
    """The fault, as reported: "the dB meters show the Pi audio volumes when the Mac is selected --
    looks like we're sharing the UI element instances across the views and Routing view data is not
    isolated to the device (mac vs pi) that's selected".

    The transport poller follows RT(), the audio ENGINE. Routing configures HW_RT(), which is
    deliberately a different choice -- the machine you are setting up need not be the one driving
    the speakers. The device LIST already respected that; the meters did not, so they showed the
    engine's levels against the other machine's strips.
    """
    from corrector import gui_core
    from corrector.runtime import Transport
    saved = gui_core.U.tport, gui_core.U.hw_tport
    try:
        gui_core.U.tport = Transport(running="corrected", playback_peak=[-12.0, -13.0])
        gui_core.U.hw_tport = Transport(running="", playback_peak=[])
        assert gui_core._tport().playback_peak == [-12.0, -13.0], "the engine's own view is intact"
        assert gui_core._hw_tport().playback_peak == [], (
            "the routing view must not borrow the engine's levels")
    finally:
        gui_core.U.tport, gui_core.U.hw_tport = saved


def test_the_sources_and_bluetooth_panel_renders_with_real_state():
    """A real frame with the arbiter's answer and a paired device in it.

    The panel sits beside the capture picker because that picker no longer chooses THE source, it
    chooses the one to fall back to -- AirPlay and Bluetooth take over on their own. Without
    something on screen saying so, the picker looks like it is being ignored.
    """
    from corrector import gui_imgui as g
    from corrector.hardware import HardwareConfig
    _setup(HardwareConfig.stereo())
    saved = g.U.src_state, g.U.bt_state
    try:
        g.U.src_state = {
            "playing": "AirPlay", "device": "hw:Loopback,1,6",
            "why": "AirPlay is streaming",
            "sources": [{"name": "AirPlay", "kind": "airplay", "device": "hw:Loopback,1,6",
                         "active": True},
                        {"name": "Bluetooth", "kind": "bluetooth", "device": "hw:Loopback,1,7",
                         "active": False},
                        {"name": "Audio", "kind": "hardware", "device": "hw:Audio,0",
                         "active": False}]}
        g.U.bt_state = {"available": True,
                        "adapter": {"name": "Antinode", "powered": True, "discoverable": True,
                                    "pairable": True},
                        "devices": [{"mac": "AA:BB:CC:DD:EE:FF", "name": "Sulka's phone",
                                     "connected": True, "trusted": True}]}
        fake = _frame(g._tab_routing)
        assert fake.calls.count("begin_child") == fake.calls.count("end_child")
        assert fake.calls.count("push_id") == fake.calls.count("pop_id"), (
            "each paired device pushes an id; an imbalance asserts inside the real imgui")
        blob = " ".join(fake.shown)
        for want in ("AirPlay", "Antinode", "Sulka's phone"):
            assert want in blob, f"{want!r} missing from the frame: {blob[:300]}"

        # ...and with no Bluetooth stack at all, which is every desktop.
        g.U.bt_state = {"available": False, "devices": []}
        fake2 = _frame(g._tab_routing)
        assert fake2.calls.count("begin_child") == fake2.calls.count("end_child")
    finally:
        g.U.src_state, g.U.bt_state = saved


def test_a_wide_card_does_not_overwrite_the_chosen_speaker_layout():
    """Picking 4.1 must STAY 4.1 on a card with more outputs than the layout uses.

    _hw_autodetect runs every frame and only ever grew the count, which was safe only while
    devices under-reported themselves. Once the 8xOUT stopped claiming to be stereo, choosing 4.1
    (5 outputs) was resized to the card's 8 on the next frame, layouts.infer had no name for 8,
    and the picker snapped back to "custom" before the user's hand left the mouse. A device's
    width is a ceiling, not a target -- except when Match devices explicitly asks (force).
    """
    from corrector import gui_feat_routing as r
    from corrector.hardware import HardwareConfig
    cfg = HardwareConfig.stereo()
    cfg.playback_device = "DAC8x"
    cfg.capture_device = "DAC8x"          # inputs only autosize from a CHOSEN capture device
    r.U.hw = cfg
    r.U.hw_devices = [{"index": 0, "name": "DAC8x", "in": 8, "out": 8}]
    saved = (r.U.layout, r.U.layout_chosen)
    try:
        cfg.outputs = 5                      # as a 4.1 layout leaves it
        cfg.inputs = 2
        r.U.layout, r.U.layout_chosen = "4.1", True
        r._hw_autodetect()
        assert cfg.outputs == 5, "the card's width overwrote the chosen layout"
        # ...but a layout describes SPEAKERS and says nothing about how many channels ARRIVE, so
        # the inputs must still follow the device. Freezing those too left the routing at 2 inputs
        # against an 8-channel bus, which simply cannot be opened.
        assert cfg.inputs == 8, "a speaker layout must not freeze the input count"

        # An INFERRED layout is only a description of what is there, so a fresh setup still
        # sizes itself from the card it is plugged into.
        cfg.outputs = 2
        r.U.layout, r.U.layout_chosen = "2.0", False
        r._hw_autodetect()
        assert cfg.outputs == 8, "an inferred layout should not block sizing from the device"

        # And Match devices (force) applies the device even against a picked layout.
        cfg.outputs = 5
        r.U.layout, r.U.layout_chosen = "4.1", True
        r._hw_autodetect(force=True)
        assert cfg.outputs == 8, "Match devices must still apply the device's width"
    finally:
        r.U.layout, r.U.layout_chosen = saved


def test_input_channels_carry_a_role_and_a_socket_and_they_differ():
    """An input has TWO facts: what the signal IS, and where it is PLUGGED IN.

    Reported as "I just see the numeric inputs on the device and don't really see what channels
    those are (port 1 L+R, port 2 L+R)" -- and as the reason the centre could not be mixed into
    the fronts, because a channel you cannot name is a channel you cannot route on purpose.
    Conflating the two would make the ordinary case -- centre arriving on port 2's left leg --
    unrepresentable.
    """
    from corrector.hardware import HardwareConfig
    cfg = HardwareConfig.stereo()
    cfg.inputs = 8
    cfg.input_format = "5.1"
    assert [cfg.input_role(i) for i in range(6)] == ["FL", "FR", "C", "LFE", "RL", "RR"]
    # Padded honestly: a card opened at 8 carrying a 5.1 programme has two channels that are
    # genuinely nothing, and "in 7" is the truthful label for them.
    assert cfg.input_role(6) == "in 7"
    # The socket is the OTHER fact, and does not track the role.
    assert cfg.input_socket(2) == "Port 2 L" and cfg.input_role(2) == "C"
    # An explicit name beats the format's label, and survives the JSON round trip.
    cfg.input_names["2"] = "Dialogue"
    assert cfg.input_label(2) == "Dialogue"
    assert HardwareConfig.from_dict(cfg.as_dict()).input_label(2) == "Dialogue"
    # With no format stored the count is guessed, so an unconfigured 5.1 source still reads right.
    cfg.input_format = ""
    cfg.inputs = 6
    assert cfg.input_role(3) == "LFE"


def test_the_user_assigns_which_hardware_input_is_which_channel():
    """The wiring is a GIVEN and the app is told about it -- not the other way round.

    The first version of this derived a channel's role from its position in SMPTE order and
    derived the socket from the same index, which silently turned a description of the wiring
    into a requirement on it: the app decided the centre was input 3, and the user was expected
    to go and move the cable. Reported exactly that way -- "rather than letting me pick which
    logical channel on each hardware port, you're now assigning those and want me to plug the
    cables to the right ports".
    """
    from corrector.hardware import HardwareConfig
    cfg = HardwareConfig.stereo()
    cfg.inputs = 8

    # A format is a PRESET: it fills the assignment in, and does not pin it.
    cfg.assign_input_preset("5.1")
    assert cfg.input_channel_for("C") == 2
    assert cfg.input_role(6) == "-", "channels the preset does not cover carry nothing"

    # The centre is actually wired to port 4's left leg. Say so, and it IS so.
    cfg.input_roles["2"] = "-"
    cfg.input_roles["6"] = "C"
    assert cfg.input_channel_for("C") == 6
    assert cfg.input_socket(6) == "Port 4 L"
    # The preset is not re-imposed afterwards, and the edit survives the JSON round trip.
    back = HardwareConfig.from_dict(cfg.as_dict())
    assert back.input_channel_for("C") == 6, "the preset overrode the user's own assignment"
    assert back.input_role(2) == "-"


def test_an_unassigned_output_does_not_look_assigned():
    """A fallback must never be shown as a choice.

    resolved_output fills both halves in from playback_device and the strip's own index, which is
    the right answer for "where would this play" and the wrong one for a picker's current value:
    an unassigned FL highlighted "channel 1" exactly as an assigned one would. Reported as "I'm
    confused about FL and FR being unassigned as I can see them assigned in the UI" -- and it
    mattered, because a 4.1 got measured with two channels that only worked by the fallback.
    """
    from corrector.hardware import HardwareConfig
    cfg = HardwareConfig.stereo()
    cfg.playback_device = "hw:dac8x"
    fl = cfg.strip(0)
    assert not cfg.output_assigned(fl), "an untouched strip is not assigned"
    # ...yet it still resolves somewhere, which is what made the two indistinguishable.
    assert cfg.resolved_output(fl) == ("hw:dac8x", 0)
    fl.device, fl.device_channel = "hw:dac8x", 0
    assert cfg.output_assigned(fl)
    # A device with no channel is still not an assignment.
    fl.device_channel = -1
    assert not cfg.output_assigned(fl)


def test_the_profile_picker_follows_the_engine_not_the_alphabet():
    """imgui renders index -1 as an EMPTY control, and index 0 is alphabetical -- neither is the
    answer when the appliance is playing something this machine has not loaded.

    Two fixes collided to produce the reported bug. `adopt` was taught to prefer the playing
    profile, but it only fires while `autoloaded` is false; the separate never-render-blank guard
    then fell back to index 0. So with nothing loaded here and an adopt already attempted, the
    desktop sat on "2.1 BASS" while the web remote and the engine both said "5.1 UUSI KORJATTU".
    """
    from corrector.gui_feat_playback import _profile_picker
    names = ["2.1 BASS", "5.1 UUSI KORJATTU"]          # deliberately alphabetical, engine plays #2

    # THE BUG: nothing loaded, adopt already spent, engine on 5.1.
    items, cur, adopt = _profile_picker(names, "", False, True, "~current",
                                       playing="5.1 UUSI KORJATTU")
    assert items[cur] == "5.1 UUSI KORJATTU", "the desktop showed the alphabetically first profile"
    assert adopt is None, "adopt is a real load; it must not fire twice"

    # A fresh start both shows AND adopts the engine's profile.
    items, cur, adopt = _profile_picker(names, "", False, False, "~current",
                                       playing="5.1 UUSI KORJATTU")
    assert items[cur] == "5.1 UUSI KORJATTU" and adopt == "5.1 UUSI KORJATTU"

    # A profile loaded HERE outranks the engine: this machine's own state is the truth locally.
    items, cur, adopt = _profile_picker(names, "2.1 BASS", False, True, "~current",
                                       playing="5.1 UUSI KORJATTU")
    assert items[cur] == "2.1 BASS" and adopt is None

    # No engine answer: fall back to the list, and never to -1.
    items, cur, _ = _profile_picker(names, "", False, True, "~current", playing="")
    assert cur == 0

    # The pseudo-entry states still take index 0, and still never blank.
    it, cur, _ = _profile_picker(names, "gone", False, True, "~current")
    assert cur == 0 and it[0] == "gone (missing)"
    it, cur, _ = _profile_picker(names, "~current", False, True, "~current")
    assert cur == 0 and "on-the-fly" in it[0]
    it, cur, _ = _profile_picker(names, "", True, True, "~current")
    assert cur == 0 and "unsaved" in it[0]

    # An active profile that IS in the list is offset correctly past a pseudo-entry's absence.
    assert _profile_picker(names, "5.1 UUSI KORJATTU", False, True, "~current")[1] == 1

    # Nothing loadable at all: nothing to select, nothing to adopt.
    assert _profile_picker([], "", False, False, "~current") == ([], -1, None)


def test_opening_the_playback_tab_does_not_engage_the_engine():
    """Rendering a view must never write to the appliance.

    Reported as "I just opened the view and it changed the volume". The Playback tab adopts the
    profile the engine is playing so its own tabs have something to show, and that adopt fell
    through to _load_profile_worker's hot-swap: opening the tab rebuilt a Playback from this
    machine's LOCAL state, restarted the engine with it, and then re-asserted this machine's fader,
    so the Pi's volume jumped to the desktop's saved value and discarded what the knob had set.

    A hot-swap is right when the USER picks a profile and never as a side effect of rendering, so
    it is now an explicit argument rather than an implication of having loaded something.
    """
    import inspect
    from corrector import gui_imgui as g
    from corrector import gui_feat_playback as pb

    sig = inspect.signature(g._load_profile_worker)
    assert "engage" in sig.parameters, "the hot-swap must be optional, not implied"
    assert sig.parameters["engage"].default is True, "picking a profile should still engage"

    src = inspect.getsource(pb._tab_playback)
    # The adopt path passes engage=False; the user-driven combo does not.
    assert "_bg(_load_profile_worker, adopt, False)" in src, \
        "adopting on render must not engage the engine"
    assert "_bg(_load_profile_worker, names[i])" in src, \
        "a profile the user picks should still hot-swap into the live stream"
    # And the volume slider reflects the engine rather than only pushing to it.
    assert "volume_db" in src, "the slider must read the engine's own level"


def test_both_interfaces_say_which_layout_is_playing():
    """"Neither the web nor the Mac interface clearly shows if playback is in 2.1 or 5.1 mode."

    The routing follows the programme, so a 5.1 setup plays a stereo album as 2.1 with the rears
    deliberately silent. That is invisible unless it is stated: a silent rear otherwise reads as a
    broken speaker, and the only way to check was reading a log. /api/state has carried the answer
    since the switch was built; neither front end was showing it prominently.
    """
    import inspect
    from corrector import remote
    from corrector import gui_feat_playback as pb

    # The page lives in assets/remote.html now, not in remote.py's source. Reading it through the
    # module attribute keeps this test pointed at whatever the service actually serves.
    page = remote.PAGE
    # The web remote renders it from the programme block, with the narrowed case marked.
    assert "id=\"mode\"" in page or "id='mode'" in page, "the web page needs a mode badge"
    assert "pg.narrowed" in page, "the web page must distinguish narrowed from full"
    assert "pg.full" in page, "and say what it was narrowed FROM"

    # The desktop states it in the Transport heading, not buried under the buttons.
    src = inspect.getsource(pb._tab_playback)
    assert 'playing as {_pg[' in src, "the desktop must state the layout in the section heading"
    i_mode, i_run = src.index("playing as"), src.index("run = _running()")
    assert i_mode < i_run, "the layout belongs above the transport, not after it"
    # Both read the same field, so they cannot disagree.
    assert "_pg.get(\"narrowed\")" in src and "narrowed" in page


def test_a_config_rebuild_adopts_the_engines_level_instead_of_imposing_one():
    """"Setting +1 dB on the Mac caused a huge boost" -- and the makeup gain was innocent.

    Measured at the time: the engine's volume filter moved exactly 1 dB (-1.09 -> -0.09), while its
    FADER jumped from -10.5 dB to 0.0. Editing makeup calls _relive_if_playing(), which restarts
    playback, and the restart then asserted this desktop's own U.volume -- stale at 0.0 while the
    appliance sat at -10.5, because the appliance's knob had moved it and this machine had never
    read it back.

    The appliance remembers its master level and re-asserts it as its control socket comes up, so
    the desktop's push is not merely wrong, it is redundant. Adopt when the engine reports a level;
    assert only when it has none (a local CamillaDSP, whose fader really does start at unity).
    """
    import inspect
    from corrector import gui_imgui as g
    src = inspect.getsource(g._camilla_worker)
    assert "volume_db" in src, "the restart path must read the engine's level"
    i_adopt = src.index("U.volume = float(_eng_db)")
    i_assert = src.index("_apply_volume()", i_adopt)
    assert i_adopt < i_assert, "adopting must come first; asserting is the fallback"
    assert "else:" in src[i_adopt:i_assert], "asserting must be the else branch, not unconditional"


def test_the_format_follower_does_not_steer_off_the_engines_capture_rms():
    """The bug that stranded a 5.1 film in 2.1, and it was a closed loop rather than a threshold.

    CamillaDSP computes capture RMS only for the channels its pipeline CONSUMES. So once the
    follower narrows the mixer, the inputs it dropped report exact digital zero however loud they
    are, and the evidence it needs to widen again no longer exists. Measured on the appliance with
    a 5.1 film playing: the raw bus carried C at -20.9 dBFS, LFE at -42.6, RL at -35.6 and RR at
    -37.7 while the engine reported -1000 for every one of them -- and the set of channels
    reporting a level was EXACTLY the set the mixer was using, in two different mixer states.

    So the follower must read the bus, not the engine.
    """
    import inspect
    from corrector import remote
    src = inspect.getsource(remote._follow_programme_format)
    assert "_input_levels()" in src, "the follower must read levels through the bus-first helper"
    assert "capture_rms" not in src.split('"""')[-1], \
        "the follower must not read the engine's capture RMS: narrowing erases it"


def test_bus_levels_are_preferred_over_the_engines_but_fall_back_to_them():
    from corrector import remote

    class _Bus:
        def __init__(self, lv):
            self._lv = lv

        def levels(self):
            return self._lv

    saved = remote.STATE.bus
    try:
        remote.STATE.bus = _Bus([-20.0, -21.0, -1000.0, -1000.0, -35.0, -42.0, -36.0, -38.0])
        got = remote._input_levels()
        assert got[4] == -35.0 and got[6] == -36.0, "the bus sees inputs the mixer is not using"

        # A meter that is not answering must NOT read as "every channel silent" -- that would
        # narrow the routing on the strength of a dead instrument.
        remote.STATE.bus = _Bus(None)
        assert remote._input_levels() != [0.0] * 8
    finally:
        remote.STATE.bus = saved


def test_a_stale_bus_reading_is_refused_rather_than_served():
    """A meter that stopped must go quiet, not keep serving its last picture of the programme."""
    import time
    from corrector import busmeter
    m = busmeter.BusMeter("hw:none", 8, 48000)
    m._levels, m._at = [-20.0] * 8, time.monotonic()
    assert m.levels() is not None
    m._at = time.monotonic() - (busmeter.STALE_AFTER_S + 1.0)
    assert m.levels() is None, "a stale reading must be refused"
    assert not m.alive


def test_the_bus_meter_reports_real_levels_and_true_silence():
    """RMS in dBFS, and exact-zero input reported the way the engine reports silence, so the two
    sources are interchangeable to every caller."""
    import numpy as np
    from corrector import busmeter
    m = busmeter.BusMeter("hw:none", 2, 48000)
    n = 4800
    loud = (np.ones(n, dtype="<i4") * (2**31 // 4))          # -12 dBFS DC, exactly
    quiet = np.zeros(n, dtype="<i4")
    buf = np.column_stack([loud, quiet]).astype("<i4").tobytes()
    m._measure(buf)
    lv = m.levels()
    assert abs(lv[0] - (-12.04)) < 0.1, lv
    assert lv[1] == busmeter.SILENT_DB


def test_the_bus_meter_assembles_a_full_block_from_short_pipe_reads():
    """`bufsize=0` gives a RAW FileIO whose read(n) returns whatever one pipe read produced.

    Treating that as EOF killed and relaunched arecord on the very first block, so the meter never
    produced a reading and the follower silently fell back to the engine levels it exists to
    escape -- while the log said only "reading hw:Loopback,1,2". Caught on the appliance, not here.
    """
    from corrector import busmeter

    class _Dribble:
        def __init__(self, data, chunk):
            self.data, self.chunk, self.i = data, chunk, 0

        def read(self, n):
            take = min(n, self.chunk, len(self.data) - self.i)
            out = self.data[self.i:self.i + take]
            self.i += take
            return out

    payload = bytes(range(256)) * 40
    assert busmeter._read_exact(_Dribble(payload, 7), len(payload)) == payload
    # A genuine EOF still ends it, rather than spinning forever on empty reads.
    assert busmeter._read_exact(_Dribble(payload[:100], 7), len(payload)) == payload[:100]


def test_the_chain_gain_instrument_counts_trims_and_the_correction_together():
    """"Why is this speaker quieter than that one" must be answerable in one request.

    The chain listing names the filters and the Gain params give the trims, but the correction is
    a Conv whose broadband gain appears in neither -- so a channel held down by its own correction
    looked identical to one that was not. Measured on the appliance once this existed: the rears
    were 2.3 and 7.5 dB below the fronts, of which 0.7 and 2.5 dB came from the corrections that
    the level match had never accounted for.
    """
    from corrector import remote
    live = {
        "filters": {
            "lvl_4": {"type": "Gain", "parameters": {"gain": -3.42}},
            "corr_4": {"type": "Conv", "parameters": {"type": "Values", "values": [0.5]}},
            "hp_4": {"type": "BiquadCombo", "parameters": {}},
            "volume": {"type": "Gain", "parameters": {"gain": -20.0}},
            "limiter": {"type": "Limiter", "parameters": {}},
        },
        "pipeline": [{"type": "Filter", "channels": [4],
                      "names": ["corr_4", "hp_4", "lvl_4", "volume", "limiter"]}],
    }
    g = remote._chain_gain_db(live)
    # -3.42 trim + a 0.5x correction (-6.02 dB), and NOT the shared volume/limiter: those are the
    # same on every channel, so counting them would drown the difference this exists to show.
    assert abs(g[4] - (-9.44)) < 0.05, g


def test_an_unreadable_correction_is_not_counted_as_unity():
    """A missing WAV must not read as "0 dB", which is indistinguishable from a filter that does
    nothing -- and would understate exactly the imbalance being hunted."""
    from corrector import remote
    assert remote._conv_band_gain_db({"type": "Wav", "filename": "/nope.wav"}, (500.0, 2000.0)) is None
    assert remote._conv_band_gain_db({"type": "Values", "values": []}, (500.0, 2000.0)) is None


def _routing_with_a_rear():
    from corrector.hardware import HardwareConfig
    cfg = HardwareConfig.from_dict({
        "enabled": True, "inputs": 8, "input_format": "5.1",
        "input_roles": {"0": "FL", "1": "FR", "4": "C", "5": "LFE", "6": "RL", "7": "RR"},
        "strips": [
            {"out": 0, "name": "FL", "role": "main", "device": "hw:x", "device_channel": 0,
             "sends": [{"input": 0, "gain_db": 0.0}]},
            {"out": 2, "name": "RL", "role": "main", "device": "hw:x", "device_channel": 4,
             "sends": [{"input": 6, "gain_db": 0.0}]},
        ],
    })
    return cfg


def test_a_level_offset_moves_only_the_level_gain_and_keeps_the_correction():
    """The splice must be as small as a reroute's, for the same reason.

    Rebuilding the whole processing asks PLAY.corrections() for the FIRs and silently produces a
    config with NONE when it cannot answer -- which is how following the programme once stripped
    the room correction and left bare crossovers. A level change may not risk that.
    """
    from corrector import remote
    live = {
        "filters": {"lvl_4": {"type": "Gain", "parameters": {"gain": -3.42, "scale": "dB"}},
                    "corr_4": {"type": "Conv", "parameters": {"type": "Wav",
                                                              "filename": "/f.wav"}},
                    "volume": {"type": "Gain", "parameters": {"gain": -1.0}}},
        "pipeline": [{"type": "Filter", "channels": [4],
                      "names": ["corr_4", "hp_4", "lvl_4", "volume", "limiter"]}],
    }
    out = remote._retrim_levels(live, _routing_with_a_rear(), "hw:x", {2: +3.42})
    assert out["filters"]["lvl_4"]["parameters"]["gain"] == 0.0, "the delta must land on lvl_N"
    assert out["filters"]["corr_4"] == live["filters"]["corr_4"], "the correction is untouched"
    assert out["pipeline"][0]["names"] == live["pipeline"][0]["names"], "the chain is untouched"
    assert live["filters"]["lvl_4"]["parameters"]["gain"] == -3.42, "and the input is not mutated"


def test_the_offset_is_a_delta_so_the_measurements_trim_survives_underneath():
    """lvl_N is user + measurement. Writing an ABSOLUTE would silently discard the measurement,
    which is exactly what an offset exists NOT to do."""
    from corrector import remote
    live = {"filters": {"lvl_4": {"type": "Gain", "parameters": {"gain": -6.68}}},
            "pipeline": [{"type": "Filter", "channels": [4], "names": ["lvl_4", "volume"]}]}
    out = remote._retrim_levels(live, _routing_with_a_rear(), "hw:x", {2: +2.0})
    assert out["filters"]["lvl_4"]["parameters"]["gain"] == -4.68


def test_a_channel_with_no_level_filter_yet_gets_one_ahead_of_the_fader():
    """A strip whose gain was zero has no lvl_N at all. It must gain one, BEFORE `volume` -- a
    trim after the master fader would be outside what the limiter sees."""
    from corrector import remote
    live = {"filters": {"volume": {"type": "Gain", "parameters": {"gain": 0.0}}},
            "pipeline": [{"type": "Filter", "channels": [4],
                          "names": ["corr_4", "volume", "limiter"]}]}
    out = remote._retrim_levels(live, _routing_with_a_rear(), "hw:x", {2: +2.5})
    assert out["filters"]["lvl_4"]["parameters"]["gain"] == 2.5
    names = out["pipeline"][0]["names"]
    assert names.index("lvl_4") < names.index("volume")


def test_a_strip_on_another_card_is_left_to_its_own_engine():
    from corrector import remote
    live = {"filters": {}, "pipeline": []}
    out = remote._retrim_levels(live, _routing_with_a_rear(), "hw:other", {2: +3.0})
    assert out["filters"] == {}, "a strip on another device must not be spliced into this one"
