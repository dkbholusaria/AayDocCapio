"""
themes.py — Centralised colour/font definitions for AayDocCapio.

Adding a new theme:
  1. Add an entry to THEMES dict with a ThemeColors instance.
  2. Wire it in the Settings → Appearance menu in app.py.
  No other file needs to change.
"""

import sys
from dataclasses import dataclass


# ── Font stacks (platform-aware) ──────────────────────────────────────────────

if sys.platform == "win32":
    UI_FONT   = "Arial, 'Segoe UI', sans-serif"
    MONO_FONT = "'Cascadia Code', 'Consolas', monospace"
elif sys.platform == "darwin":
    UI_FONT   = "'Avenir Next', Arial"
    MONO_FONT = "'Menlo', monospace"
else:
    UI_FONT   = "Arial, sans-serif"
    MONO_FONT = "monospace"

# Single-name versions used for QFont() calls in Python code
UI_FONT_NAME   = "Arial"      if sys.platform == "win32" else "Avenir Next"
MONO_FONT_NAME = "Cascadia Code" if sys.platform == "win32" else "Menlo"


# ── ThemeColors dataclass ─────────────────────────────────────────────────────

@dataclass
class ThemeColors:
    name: str

    # Backgrounds
    bg_window:    str   # main window / dialog background
    bg_panel:     str   # card / settings bar background
    bg_input:     str   # text inputs, combos
    bg_input_focus: str # focused input background
    bg_table:     str   # table background
    bg_table_alt: str   # alternating row colour
    bg_header:    str   # table / settings bar header
    bg_log:       str   # live log panel
    bg_log_hdr:   str   # log panel header bar
    bg_menu:      str   # popup menu background
    bg_menubar:   str   # menu bar background
    bg_checkbox:  str   # checkbox indicator background

    # Foreground / text
    text_primary:  str  # main body text
    text_muted:    str  # captions, placeholders, column headers
    text_disabled: str  # disabled widget text
    text_log:      str  # log panel text colour

    # Borders
    border:       str   # default border colour
    border_focus: str   # focused input border
    border_menu:  str   # popup menu border (stronger in light theme for visibility)
    bg_tooltip:   str   # tooltip background
    grid:         str   # table grid lines

    # Accent / interactive
    accent:       str   # primary accent (buttons, links)
    accent_hover: str   # accent on hover
    accent_light: str   # light accent (selected row background)
    accent_text:  str   # text on accent background

    # Row selection highlight
    row_selected_bg: str
    row_selected_fg: str

    # Scrollbar
    scrollbar_handle:       str
    scrollbar_handle_hover: str

    # Hub accents (F-77a nav rail active-state / ribbon tint per domain)
    accent_home: str   # Home / Clients
    accent_it:   str   # Income Tax
    accent_gst:  str   # GST (placeholder hub)
    accent_tds:  str   # TDS (placeholder hub)
    accent_mca:  str   # MCA (placeholder hub)
    accent_litigation: str   # Litigation hub (F-26)

    # Semantic status colours (B-01) — text colour + light background per
    # status, mirroring the accent/accent_light pattern above.
    success:    str
    success_bg: str
    error:      str
    error_bg:   str
    warning:    str
    warning_bg: str
    info:       str
    info_bg:    str

    # Live Logs panel (B-101) — intentionally theme-invariant: the log stays
    # dark in both themes, so these are defaults shared by every theme rather
    # than duplicated per palette. All values meet 4.5:1 on log_panel.
    log_panel:            str = "#0F1923"
    log_header:           str = "#1A2636"
    log_header_border:    str = "#1E293B"
    log_header_text:      str = "#CBD5E1"
    log_muted:            str = "#94A3B8"
    log_button_bg:        str = "#1E293B"
    log_button_fg:        str = "#CBD5E1"
    log_button_hover_bg:  str = "#334155"
    log_button_hover_fg:  str = "#E2E8F0"
    log_success:          str = "#34D399"
    log_error:            str = "#F87171"
    log_warning:          str = "#FBBF24"
    log_debug:            str = "#94A3B8"
    log_info:             str = "#7DD3FC"
    log_timestamp:        str = "#94A3B8"


# ── Theme definitions ─────────────────────────────────────────────────────────

THEMES: dict[str, ThemeColors] = {

    "light": ThemeColors(
        name            = "Light",

        bg_window       = "#FFFFFF",
        bg_panel        = "#FFFFFF",
        bg_input        = "#FFFFFF",
        bg_input_focus  = "#FAFBFF",
        bg_table        = "#FFFFFF",
        bg_table_alt    = "#F8FAFC",
        bg_header       = "#FFFFFF",
        bg_log          = "#0F172A",
        bg_log_hdr      = "#1E293B",
        bg_menu         = "#FFFFFF",
        bg_menubar      = "#F5F7FA",
        bg_checkbox     = "#FFFFFF",

        text_primary    = "#0F172A",
        text_muted      = "#64748B",
        text_disabled   = "#64748B",
        text_log        = "#7DD3FC",

        border          = "#64748B",
        border_focus    = "#3B82F6",
        border_menu     = "#475569",
        bg_tooltip      = "#FFFDE7",
        grid            = "#E2E8F0",

        accent          = "#2563EB",
        accent_hover    = "#1D4ED8",
        accent_light    = "#DBEAFE",
        accent_text     = "#FFFFFF",

        row_selected_bg = "#FFFFFF",
        row_selected_fg = "#DC2626",

        scrollbar_handle       = "#64748B",
        scrollbar_handle_hover = "#475569",

        accent_home     = "#2563EB",
        accent_it       = "#9F1239",
        accent_gst      = "#15803D",
        accent_tds      = "#0F766E",
        accent_mca      = "#7E22CE",
        accent_litigation = "#B45309",

        success         = "#166534",
        success_bg      = "#D1FAE5",
        error           = "#B91C1C",
        error_bg        = "#FEF2F2",
        warning         = "#B45309",
        warning_bg      = "#FFF7ED",
        info            = "#1D4ED8",
        info_bg         = "#EFF6FF",
    ),

    "dark": ThemeColors(
        name            = "Dark Navy",

        bg_window       = "#0A1628",
        bg_panel        = "#0D1F3C",
        bg_input        = "#0F2040",
        bg_input_focus  = "#0D1F3C",
        bg_table        = "#0A1628",
        bg_table_alt    = "#0D1F3C",
        bg_header       = "#0D1F3C",
        bg_log          = "#060F1E",
        bg_log_hdr      = "#0F2040",
        bg_menu         = "#0F2040",
        bg_menubar      = "#122036",
        bg_checkbox     = "#0F2040",

        text_primary    = "#FFFFFF",
        text_muted      = "#CBD5E1",
        text_disabled   = "#94A3B8",
        text_log        = "#7DD3FC",

        border          = "#54739B",
        border_focus    = "#3B82F6",
        border_menu     = "#54739B",
        bg_tooltip      = "#0F2040",
        grid            = "#1E3A5F",

        accent          = "#2563EB",
        accent_hover    = "#1D4ED8",
        accent_light    = "#1E3A5F",
        accent_text     = "#FFFFFF",

        row_selected_bg = "#0D1F3C",
        row_selected_fg = "#60A5FA",

        scrollbar_handle       = "#54739B",
        scrollbar_handle_hover = "#6B8CB8",

        accent_home     = "#2563EB",
        accent_it       = "#F43F5E",
        accent_gst      = "#4ADE80",
        accent_tds      = "#2DD4BF",
        accent_mca      = "#C084FC",
        accent_litigation = "#FBBF24",

        success         = "#16A34A",
        success_bg      = "#0F2B1C",
        error           = "#EF4444",
        error_bg        = "#2E1414",
        warning         = "#D97706",
        warning_bg      = "#2E2107",
        info            = "#60A5FA",
        info_bg         = "#0F2040",
    ),
}


# ── WCAG contrast helpers (F-17) ─────────────────────────────────────────────

def _hex_to_rgb(value: str) -> tuple[float, float, float]:
    value = value.strip().lstrip("#")
    if len(value) == 3:
        value = "".join(c * 2 for c in value)
    if len(value) != 6:
        raise ValueError(f"Unsupported colour: {value!r}")
    return tuple(int(value[i:i + 2], 16) / 255.0 for i in (0, 2, 4))


def relative_luminance(color: str) -> float:
    def _linear(channel: float) -> float:
        return channel / 12.92 if channel <= 0.04045 else ((channel + 0.055) / 1.055) ** 2.4

    r, g, b = (_linear(c) for c in _hex_to_rgb(color))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast_ratio(foreground: str, background: str) -> float:
    """WCAG 2.x contrast ratio between two hex colours."""
    a = relative_luminance(foreground)
    b = relative_luminance(background)
    lighter, darker = max(a, b), min(a, b)
    return (lighter + 0.05) / (darker + 0.05)


def contrast_checks(t: ThemeColors) -> list[tuple[str, str, str, float]]:
    """Return ``(label, foreground, background, required_ratio)`` for the
    colour pairs F-17 guarantees in both themes.

    Normal text needs AA 4.5:1; large text and UI boundaries (focus rings,
    input/menu borders) need 3:1.
    """
    surfaces = {
        "window": t.bg_window,
        "panel": t.bg_panel,
        "input": t.bg_input,
        "table": t.bg_table,
        "table_alt": t.bg_table_alt,
        "header": t.bg_header,
        "menu": t.bg_menu,
    }
    checks: list[tuple[str, str, str, float]] = []
    for name, bg in surfaces.items():
        checks.append((f"primary on {name}", t.text_primary, bg, 4.5))
        checks.append((f"muted on {name}", t.text_muted, bg, 4.5))
        # Disabled text is exempt from WCAG 4.5:1, but it must still be
        # perceivable; hold it to the 3:1 non-text level.
        checks.append((f"disabled on {name}", t.text_disabled, bg, 3.0))
    checks.extend([
        ("accent text on accent", t.accent_text, t.accent, 4.5),
        ("accent text on accent hover", t.accent_text, t.accent_hover, 4.5),
        ("success on success bg", t.success, t.success_bg, 4.5),
        ("error on error bg", t.error, t.error_bg, 4.5),
        ("warning on warning bg", t.warning, t.warning_bg, 4.5),
        ("info on info bg", t.info, t.info_bg, 4.5),
        ("selected row text", t.row_selected_fg, t.row_selected_bg, 4.5),
        ("focus ring on window", t.border_focus, t.bg_window, 3.0),
        ("focus ring on panel", t.border_focus, t.bg_panel, 3.0),
        ("border on window", t.border, t.bg_window, 3.0),
        ("border on panel", t.border, t.bg_panel, 3.0),
        ("menu border on menu", t.border_menu, t.bg_menu, 3.0),
        ("scrollbar on window", t.scrollbar_handle, t.bg_window, 3.0),
    ])
    return checks


# ── Stylesheet builder ────────────────────────────────────────────────────────

def build_stylesheet(t: ThemeColors) -> str:
    return f"""
QMainWindow, QDialog {{ background: {t.bg_window}; }}
QMessageBox {{ background: {t.bg_window}; }}
QMessageBox QLabel {{ color: {t.text_primary}; background: transparent; }}
QMessageBox QPushButton {{
    background: {t.accent}; color: {t.accent_text}; border: none;
    border-radius: 5px; padding: 6px 18px; font-size: 13px; min-width: 70px;
}}
QMessageBox QPushButton:hover {{ background: {t.accent_hover}; }}
QWidget {{ font-family: {UI_FONT}; font-size: 13px; color: {t.text_primary}; }}
QLabel  {{ color: {t.text_primary}; font-size: 13px; }}

/* F-17: keyboard focus must be visible in both themes. */
QPushButton:focus, QToolButton:focus {{
    border: 2px solid {t.border_focus};
}}
QCheckBox:focus, QRadioButton:focus {{
    color: {t.text_primary};
    background: {t.accent_light};
    border-radius: 4px;
}}
QAbstractItemView:focus {{
    border: 2px solid {t.border_focus};
}}
QMenuBar::item:selected {{
    border: 1px solid {t.border_focus};
}}

QLineEdit {{
    background: {t.bg_input};
    border: 1.5px solid {t.border};
    border-radius: 6px;
    padding: 4px 10px;
    font-size: 13px;
    color: {t.text_primary};
    min-height: 28px;
    selection-background-color: {t.accent_light};
}}
QLineEdit:hover  {{ border-color: {t.accent}; }}
QLineEdit:focus  {{ border: 1.5px solid {t.border_focus}; background: {t.bg_input_focus}; outline: none; }}
QLineEdit:disabled {{ background: {t.bg_window}; color: {t.text_disabled}; border-color: {t.border}; }}
QLineEdit::placeholder {{ color: {t.text_muted}; }}

QComboBox {{
    background: {t.bg_input};
    border: 1.5px solid {t.border};
    border-radius: 6px;
    padding: 4px 10px;
    font-size: 13px;
    color: {t.text_primary};
    min-height: 26px;
    min-width: 120px;
}}
QComboBox:hover {{ border-color: {t.accent}; }}
QComboBox:focus {{ border: 1.5px solid {t.border_focus}; }}
QComboBox::drop-down {{ border: none; width: 28px; subcontrol-origin: padding; subcontrol-position: right center; }}
QComboBox::down-arrow {{ image: url(resources/icons/chevron_down.png); width: 10px; height: 6px; }}
QComboBox QAbstractItemView {{
    border: 1px solid {t.border};
    background: {t.bg_input};
    color: {t.text_primary};
    outline: none;
    selection-background-color: {t.accent};
    selection-color: {t.accent_text};
    show-decoration-selected: 1;
}}

QCheckBox {{ font-size: 13px; color: {t.text_primary}; spacing: 8px; background: transparent; }}
QCheckBox::indicator {{
    width: 17px; height: 17px;
    border: 1.5px solid {t.border};
    border-radius: 4px;
    background: {t.bg_checkbox};
}}
QCheckBox::indicator:hover   {{ border-color: {t.border_focus}; }}
QCheckBox::indicator:checked {{
    background: {t.accent};
    border-color: {t.accent};
    image: url(resources/check_white.png);
}}
QCheckBox::indicator:disabled {{ background: {t.bg_window}; border-color: {t.border}; }}

QScrollArea {{ border: none; background: transparent; }}
QScrollBar:vertical {{
    background: transparent; width: 6px; border-radius: 3px; margin: 4px 2px;
}}
QScrollBar::handle:vertical {{
    background: {t.scrollbar_handle}; border-radius: 3px; min-height: 28px;
}}
QScrollBar::handle:vertical:hover {{ background: {t.scrollbar_handle_hover}; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}

QTextEdit {{
    background: {t.bg_log};
    border: none;
    font-family: {MONO_FONT};
    font-size: 11px;
    color: {t.text_log};
    padding: 8px 12px;
}}

QToolTip {{
    background-color: {t.bg_tooltip}; color: {t.text_primary};
    border: 1px solid {t.border_menu}; border-radius: 4px;
    padding: 5px 9px; font-size: 11px;
    opacity: 255;
}}

QMenu {{
    background: {t.bg_menu};
    border: 1.5px solid {t.border_menu};
    border-radius: 6px;
    padding: 4px 0;
    icon-size: 20px;
}}
QMenu::item {{ padding: 7px 20px 7px 12px; color: {t.text_primary}; }}
QMenu::item:selected {{ background: {t.accent}; color: {t.accent_text}; }}
QMenu::separator {{ height: 1px; background: {t.border_menu}; margin: 4px 0; }}
QMenu::icon {{ padding-left: 6px; }}

QMenuBar {{
    background: {t.bg_menubar};
    color: {t.text_primary};
    border-bottom: 1px solid {t.border};
    font-size: 13px;
}}
QMenuBar::item {{ background: transparent; padding: 4px 10px; }}
QMenuBar::item:selected {{ background: {t.bg_input}; border-radius: 4px; }}
"""


def get_theme(name: str) -> ThemeColors:
    """Return theme by name, falling back to light if unknown."""
    return THEMES.get(name, THEMES["light"])
