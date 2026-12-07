"""Tema escuro com visual de games para a interface Tkinter (ttk, base "clam")."""
import tkinter as tk
from tkinter import font, ttk

BG, SURFACE, SURFACE_2, DEEP = "#11131d", "#1a1e2e", "#252b42", "#0a0c13"
BORDER = "#2e3550"
TEXT, MUTED = "#e9ecf8", "#8d95b5"
ACCENT, ACCENT_HOVER, ACCENT_PRESSED, CYAN = "#7c5cff", "#9378ff", "#6a4ae0", "#22d3ee"
GOOD, WARN, BAD = "#34d399", "#fbbf24", "#f87171"
FONT = "Segoe UI"


def _mix(start, end, amount):
    a, b = (tuple(int(color[i:i + 2], 16) for i in (1, 3, 5)) for color in (start, end))
    return "#%02x%02x%02x" % tuple(round(x + (y - x) * amount) for x, y in zip(a, b))


def gradient_bar(parent, height=3, start=ACCENT, end=CYAN):
    """Faixa fina em degradê usada como detalhe de destaque."""
    canvas = tk.Canvas(parent, height=height, highlightthickness=0, borderwidth=0, background=BG)

    def draw(event):
        canvas.delete("all")
        width = max(event.width, 1)
        steps = min(width, 160)
        for i in range(steps):
            canvas.create_rectangle(i * width / steps, 0, (i + 1) * width / steps + 1, height,
                                    fill=_mix(start, end, i / max(steps - 1, 1)), outline="")
    canvas.bind("<Configure>", draw)
    return canvas


def _button(style, name, base, hover, pressed, foreground=TEXT, bold=False):
    style.configure(name, background=base, foreground=foreground, bordercolor=base, lightcolor=base, darkcolor=base,
                    padding=(14, 7), borderwidth=1, focusthickness=0, relief="flat",
                    font=(FONT, 10, "bold" if bold else "normal"))
    states = [("disabled", SURFACE), ("pressed", pressed), ("active", hover)]
    style.map(name, background=states, bordercolor=states, lightcolor=states, darkcolor=states,
              foreground=[("disabled", MUTED)])


def apply(root):
    for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont", "TkCaptionFont", "TkFixedFont"):
        try:
            font.nametofont(name).configure(family=FONT if name != "TkFixedFont" else "Consolas", size=10)
        except tk.TclError:
            pass
    root.configure(background=BG)
    for pattern, value in (("*Listbox.background", SURFACE), ("*Listbox.foreground", TEXT),
                           ("*Listbox.selectBackground", ACCENT), ("*Listbox.selectForeground", "white"),
                           ("*Listbox.highlightThickness", 0), ("*Listbox.borderWidth", 0),
                           ("*Text.background", SURFACE), ("*Text.foreground", TEXT),
                           ("*TCombobox*Listbox.background", SURFACE_2), ("*TCombobox*Listbox.foreground", TEXT),
                           ("*TCombobox*Listbox.selectBackground", ACCENT), ("*TCombobox*Listbox.selectForeground", "white"),
                           ("*Menu.background", SURFACE), ("*Menu.foreground", TEXT),
                           ("*Menu.activeBackground", ACCENT), ("*Menu.activeForeground", "white")):
        root.option_add(pattern, value)

    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure(".", background=BG, foreground=TEXT, fieldbackground=SURFACE_2, bordercolor=BORDER,
                    lightcolor=BG, darkcolor=BG, troughcolor=SURFACE_2, focuscolor=BG, font=(FONT, 10))

    style.configure("TLabel", background=BG, foreground=TEXT)
    style.configure("Muted.TLabel", foreground=MUTED)
    style.configure("Card.TFrame", background=SURFACE)
    style.configure("Card.TLabel", background=SURFACE)
    style.configure("CardMuted.TLabel", background=SURFACE, foreground=MUTED)
    style.configure("Brand.TLabel", background=SURFACE, font=(FONT, 24, "bold"))
    style.configure("BrandAccent.TLabel", background=SURFACE, foreground=CYAN, font=(FONT, 24, "bold"))
    style.configure("PillOn.TLabel", background=SURFACE_2, foreground=GOOD, font=(FONT, 10, "bold"))
    style.configure("PillOff.TLabel", background=SURFACE_2, foreground=MUTED, font=(FONT, 10, "bold"))

    _button(style, "TButton", SURFACE_2, BORDER, "#3a4366")
    _button(style, "Accent.TButton", ACCENT, ACCENT_HOVER, ACCENT_PRESSED, "white", bold=True)
    _button(style, "Danger.TButton", "#b4384a", "#cf4a5e", "#9a2f3f", "white")

    style.configure("TEntry", fieldbackground=SURFACE_2, foreground=TEXT, insertcolor=TEXT, bordercolor=BORDER,
                    lightcolor=SURFACE_2, darkcolor=SURFACE_2, padding=6)
    style.map("TEntry", bordercolor=[("focus", ACCENT)], fieldbackground=[("readonly", SURFACE_2)],
              foreground=[("readonly", TEXT)])
    style.configure("TCombobox", fieldbackground=SURFACE_2, background=SURFACE_2, foreground=TEXT, arrowcolor=TEXT,
                    bordercolor=BORDER, lightcolor=SURFACE_2, darkcolor=SURFACE_2, padding=6,
                    selectbackground=SURFACE_2, selectforeground=TEXT)
    style.map("TCombobox", fieldbackground=[("readonly", SURFACE_2)], selectbackground=[("readonly", SURFACE_2)],
              selectforeground=[("readonly", TEXT)], bordercolor=[("focus", ACCENT)],
              background=[("active", BORDER)], arrowcolor=[("active", CYAN)])

    style.configure("TCheckbutton", background=BG, foreground=TEXT, indicatorbackground=SURFACE_2,
                    indicatorforeground="white", upperbordercolor=BORDER, lowerbordercolor=BORDER, padding=3)
    style.map("TCheckbutton", background=[("active", BG)], foreground=[("active", CYAN)],
              indicatorbackground=[("selected", ACCENT), ("pressed", BORDER)])

    style.configure("TNotebook", background=BG, borderwidth=0, bordercolor=BORDER, lightcolor=BG, darkcolor=BG,
                    tabmargins=(0, 0, 0, 0))
    style.configure("TNotebook.Tab", background=DEEP, foreground=MUTED, padding=(24, 11), borderwidth=0,
                    lightcolor=DEEP, darkcolor=DEEP, bordercolor=DEEP, font=(FONT, 10, "bold"))
    style.map("TNotebook.Tab", background=[("selected", BG), ("active", SURFACE)],
              foreground=[("selected", CYAN), ("active", TEXT)], lightcolor=[("selected", BG)],
              darkcolor=[("selected", BG)], bordercolor=[("selected", BG)], expand=[("selected", (0, 0, 0, 0))])

    style.configure("TLabelframe", background=BG, bordercolor=BORDER, lightcolor=BORDER, darkcolor=BORDER,
                    relief="solid", borderwidth=1)
    style.configure("TLabelframe.Label", background=BG, foreground=CYAN, font=(FONT, 10, "bold"))

    style.configure("Treeview", background=SURFACE, fieldbackground=SURFACE, foreground=TEXT, rowheight=30,
                    borderwidth=0, bordercolor=SURFACE, lightcolor=SURFACE, darkcolor=SURFACE)
    style.map("Treeview", background=[("selected", ACCENT)], foreground=[("selected", "white")])
    style.configure("Treeview.Heading", background=DEEP, foreground=MUTED, relief="flat", padding=(8, 8),
                    borderwidth=0, font=(FONT, 9, "bold"))
    style.map("Treeview.Heading", background=[("active", SURFACE_2)], foreground=[("active", TEXT)])

    style.configure("Vertical.TScrollbar", background=SURFACE_2, troughcolor=BG, bordercolor=BG, arrowcolor=MUTED,
                    lightcolor=SURFACE_2, darkcolor=SURFACE_2, gripcount=0)
    style.map("Vertical.TScrollbar", background=[("active", BORDER)])

    style.configure("Horizontal.TProgressbar", background=ACCENT, troughcolor=SURFACE_2, bordercolor=SURFACE_2,
                    lightcolor=ACCENT, darkcolor=ACCENT, thickness=8)
    style.configure("Cyan.Horizontal.TProgressbar", background=CYAN, troughcolor=SURFACE_2, bordercolor=SURFACE_2,
                    lightcolor=CYAN, darkcolor=CYAN, thickness=6)
    return style
