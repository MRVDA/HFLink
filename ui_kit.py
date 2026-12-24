# UVLink / HF Courier UI kit - Copyright (C) 2026 MRVDA and contributors, GPL-3.0
#
# This program is free software: you can redistribute it and/or modify it under the
# terms of the GNU General Public License as published by the Free Software Foundation,
# either version 3 of the License, or (at your option) any later version.
# This program is distributed in the hope that it will be useful, but WITHOUT ANY
# WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A
# PARTICULAR PURPOSE. See the GNU General Public License (LICENSE file) for details.
"""
The exact look of UVLink 0.1.0-dev, as one drop-in module.

Every number here (corner radius, sizes, spacing, fonts, colors) is copied from UVLink's gui.py.
Build every screen ONLY from these functions. Do not pass colors, fonts or sizes anywhere else.

    import customtkinter as ctk
    from ui_kit import Kit
    ctk.set_appearance_mode("dark")
    root = ctk.CTk()
    kit = Kit(root, "Olive drab")
    shell = kit.shell(title="HF Courier", tabs=["Inbox", "Send", "Network"], on_tab=show_tab, on_stop=stop, on_menu=menu)

Needs: customtkinter==5.2.2 and themes.py (next to this file).
"""

import time
import tkinter as tk

import customtkinter as ctk

import themes

# ---- the formula: these are the only sizes used anywhere --------------------------------
WIN_W, WIN_H, WIN_MIN_W, WIN_MIN_H = 1080, 720, 900, 620
EDGE = 16             # space between the window edge and everything
GAP = 6               # space between panels / rows of the shell
INNER = 14            # space inside a panel (left/right)
R_BUTTON = 12         # corner radius: buttons, tab bar, banner, list cards' parent
R_PANEL = 14          # corner radius: panels and scrollable lists
R_FIELD = 10          # corner radius: entries, text boxes, dropdowns, list rows
R_PILL = 14           # corner radius: pills in the top bar
BTN_H = 36            # normal button / tab bar height
STOP_W, STOP_H = 140, 44
FONT = 14             # body text, buttons, entries
FONT_SMALL = 13       # pills, hints, status line
FONT_TINY = 12        # secondary text inside list rows
FONT_HEAD = 16        # panel headings (bold)
FONT_TITLE = 20       # program name (bold)
FONT_DIALOG = 18      # dialog headings (bold)


def mmss(sec):
    sec = max(0, int(round(sec)))
    return "%d:%02d" % (sec // 60, sec % 60)


class Kit:
    def __init__(self, root, theme_name=themes.DEFAULT):
        self.root = root
        self.theme = theme_name
        self.P = themes.palette(theme_name)
        self.popups = {}

    def set_theme(self, name):
        """Change theme. Afterwards the app must destroy its widgets and build its screens again."""
        self.theme = name
        self.P = themes.palette(name)

    # ------------------------------------------------------------ basic widgets
    def font(self, size=FONT, bold=False):
        return ctk.CTkFont(size=size, weight="bold" if bold else "normal")

    def button(self, master, text, command, kind="plain", width=120, height=BTN_H):
        """kind: "accent" = the main action (one per area), "plain" = everything else, "stop" = red."""
        P = self.P
        if kind == "accent":
            fg, hv, tc = P["accent"], P["accent2"], P["on_accent"]
        elif kind == "stop":
            fg, hv, tc = P["stop"], P["emerg"], P["stop_text"]
        else:
            fg, hv, tc = P["panel2"], P["rx"], P["text"]
        return ctk.CTkButton(master, text=text, command=command, fg_color=fg, hover_color=hv, text_color=tc,
                             corner_radius=R_BUTTON, width=width, height=height, font=self.font(FONT, kind != "plain"))

    def label(self, master, text="", size=FONT, bold=False, color=None, **kw):
        return ctk.CTkLabel(master, text=text, text_color=color or self.P["text"], font=self.font(size, bold), **kw)

    def heading(self, master, text):
        """Panel heading: 16 bold, left aligned, 14 px in, 12 px from the top."""
        w = self.label(master, text, FONT_HEAD, True, anchor="w")
        w.pack(fill="x", padx=INNER, pady=(12, 4))
        return w

    def hint(self, master, text, **kw):
        return self.label(master, text, FONT_SMALL, color=self.P["muted"], **kw)

    def pill(self, master, text="", color=None):
        return self.label(master, text, FONT_SMALL, color=color, fg_color=self.P["panel"], corner_radius=R_PILL, padx=12)

    def frame(self, master, color=None, radius=R_PANEL):
        """A rounded panel."""
        return ctk.CTkFrame(master, fg_color=color or self.P["panel"], corner_radius=radius)

    def clear(self, master):
        return ctk.CTkFrame(master, fg_color="transparent")

    def scroll(self, master):
        """A rounded scrolling list panel."""
        return ctk.CTkScrollableFrame(master, fg_color=self.P["panel"], corner_radius=R_PANEL,
                                      scrollbar_button_color=self.P["panel2"])

    def row(self, master, color=None):
        """One rounded row inside a list."""
        r = ctk.CTkFrame(master, fg_color=color or self.P["panel2"], corner_radius=R_FIELD)
        r.pack(fill="x", padx=6, pady=3)
        return r

    def option(self, master, values, command=None, width=200, variable=None):
        P = self.P
        return ctk.CTkOptionMenu(master, values=values or ["-"], command=command, width=width, variable=variable,
                                 fg_color=P["panel2"], button_color=P["panel2"], button_hover_color=P["rx"],
                                 text_color=P["text"], dropdown_fg_color=P["panel"], dropdown_text_color=P["text"],
                                 dropdown_hover_color=P["panel2"], corner_radius=R_FIELD, font=self.font(FONT),
                                 dropdown_font=self.font(FONT))

    def entry(self, master, placeholder="", width=200):
        P = self.P
        return ctk.CTkEntry(master, placeholder_text=placeholder, width=width, fg_color=P["entry"],
                            border_color=P["panel2"], text_color=P["text"], corner_radius=R_FIELD, height=34,
                            font=self.font(FONT))

    def textbox(self, master, height=120):
        P = self.P
        return ctk.CTkTextbox(master, height=height, fg_color=P["entry"], text_color=P["text"], border_width=0,
                              corner_radius=R_FIELD, wrap="word", font=self.font(FONT))

    def segmented(self, master, values, command=None, height=None, size=FONT):
        """Tab bar, or a small choice like Small / Medium / Large."""
        P = self.P
        kw = {"height": height} if height else {}
        return ctk.CTkSegmentedButton(master, values=values, command=command, font=self.font(size),
                                      fg_color=P["panel"], selected_color=P["accent"],
                                      selected_hover_color=P["accent2"], unselected_color=P["panel"],
                                      unselected_hover_color=P["panel2"], text_color=P["text"],
                                      corner_radius=R_BUTTON, **kw)

    def switch(self, master, text, command):
        P = self.P
        return ctk.CTkSwitch(master, text=text, command=command, text_color=P["text"], progress_color=P["accent"],
                             button_color=P["text"], fg_color=P["panel2"], font=self.font(FONT_SMALL))

    def checkbox(self, master, text, variable=None, danger=False):
        P = self.P
        c = P["emerg"] if danger else P["accent"]
        return ctk.CTkCheckBox(master, text=text, variable=variable, text_color=c if danger else P["text"],
                               fg_color=c, hover_color=P["accent2"] if not danger else c, border_color=P["muted"],
                               font=self.font(FONT, danger))

    def slider(self, master, from_, to, steps=None, width=360, command=None):
        P = self.P
        return ctk.CTkSlider(master, from_=from_, to=to, number_of_steps=steps, progress_color=P["accent"],
                             button_color=P["accent2"], button_hover_color=P["accent"], fg_color=P["panel2"],
                             width=width, command=command)

    def progress(self, master, width=360):
        b = ctk.CTkProgressBar(master, progress_color=self.P["accent"], fg_color=self.P["panel2"], width=width)
        b.set(0)
        return b

    def canvas(self, master, **kw):
        """A plain tkinter Canvas (waterfall, map) that blends into a rounded panel."""
        return tk.Canvas(master, bg=self.P["panel"], highlightthickness=0, bd=0, **kw)

    # ------------------------------------------------------------ the main window shell
    def shell(self, title, tabs, on_tab, on_stop, on_menu, banner_text="", banner_values=None, on_banner=None):
        """Builds UVLink's window layout and returns a dict of the parts:
        top, title, pills (frame to add pills into, left side), txrx, menu_btn, banner, banner_text,
        banner_menu, tabbar, body (put each tab's content here), status, stop."""
        root, P = self.root, self.P
        for w in root.winfo_children():
            if not isinstance(w, ctk.CTkToplevel):
                w.destroy()
        root.configure(fg_color=P["bg"])
        s = {}
        top = self.clear(root)
        top.pack(fill="x", padx=EDGE, pady=(14, 6))
        s["top"] = top
        s["title"] = self.label(top, title, FONT_TITLE, True)
        s["title"].pack(side="left", padx=(2, 12))
        s["pills"] = self.clear(top)
        s["pills"].pack(side="left")
        s["menu_btn"] = self.button(top, "Menu", on_menu, width=90, height=32)
        s["menu_btn"].pack(side="right", padx=4)
        s["txrx"] = self.pill(top, "  Receiving")
        s["txrx"].pack(side="right", padx=4)

        b = ctk.CTkFrame(root, fg_color=P["warn_bg"], border_color=P["warn_border"], border_width=1,
                         corner_radius=R_BUTTON)
        b.pack(fill="x", padx=EDGE, pady=GAP)
        s["banner"] = b
        s["banner_text"] = self.label(b, banner_text, FONT)
        s["banner_text"].pack(side="left", padx=12, pady=8)
        s["banner_menu"] = None
        if banner_values:
            s["banner_menu"] = self.option(b, banner_values, on_banner, width=230)
            s["banner_menu"].pack(side="right", padx=10, pady=6)

        s["tabbar"] = self.segmented(root, tabs, on_tab, height=BTN_H)
        s["tabbar"].pack(fill="x", padx=EDGE, pady=GAP)
        s["body"] = self.clear(root)
        s["body"].pack(fill="both", expand=True, padx=EDGE, pady=GAP)

        bottom = self.clear(root)
        bottom.pack(fill="x", padx=EDGE, pady=(4, 14))
        s["status"] = self.hint(bottom, "", anchor="w")
        s["status"].pack(side="left", fill="x", expand=True)
        s["stop"] = self.button(bottom, "STOP", on_stop, kind="stop", width=STOP_W, height=STOP_H)
        s["stop"].pack(side="right")
        if tabs:
            s["tabbar"].set(tabs[0])
        self.s = s
        return s

    def set_tx(self, on, label=""):
        """Transmit light in the top bar: same color in every theme."""
        if on:
            self.s["txrx"].configure(text="●  Transmitting", text_color=self.P["tx"])
        else:
            self.s["txrx"].configure(text="  Receiving", text_color=self.P["text"])

    def status(self, text, danger=False):
        self.s["status"].configure(text=text, text_color=self.P["emerg"] if danger else self.P["muted"])

    def clear_body(self):
        for w in self.s["body"].winfo_children():
            w.destroy()
        return self.s["body"]

    def two_columns(self, master, left_weight=1, right_weight=1, rows=1):
        """UVLink's side-by-side panels. Returns the grid frame; place children with
        .grid(row=r, column=0/1, sticky="nsew", padx=(0, 6) / (6, 0))."""
        g = self.clear(master)
        g.pack(fill="both", expand=True)
        g.columnconfigure(0, weight=left_weight, uniform="c")
        g.columnconfigure(1, weight=right_weight, uniform="c")
        for r in range(rows):
            g.rowconfigure(r, weight=1 if r == rows - 1 else 0)
        return g

    # ------------------------------------------------------------ pop-ups and dialogs
    def popup(self, key, title, text, actions, countdown_to=None):
        """Small rounded window centered over the main window. actions: [(label, fn or None), ...];
        the first one is the accent button."""
        P = self.P
        self.close_popup(key)
        d = ctk.CTkToplevel(self.root)
        d.title(title)
        d.configure(fg_color=P["bg"])
        d.attributes("-topmost", True)
        d.resizable(False, False)
        box = self.frame(d)
        box.pack(fill="both", expand=True, padx=12, pady=12)
        self.label(box, text, 15, wraplength=380, justify="left").pack(padx=18, pady=(16, 6))
        if countdown_to:
            cd = self.label(box, "", FONT, True, color=P["accent"])
            cd.pack()

            def upd():
                if not d.winfo_exists():
                    return
                left = countdown_to - time.time()
                cd.configure(text=("Your turn in %s" % mmss(left)) if left > 0 else "Your turn is now")
                d.after(500, upd)
            upd()
        r = self.clear(box)
        r.pack(pady=14)

        def wrap(fn):
            def go():
                d.destroy()
                self.popups.pop(key, None)
                if fn:
                    fn()
            return go
        for i, (lab, fn) in enumerate(actions):
            self.button(r, lab, wrap(fn), kind="accent" if i == 0 else "plain", width=140).pack(side="left", padx=6)
        self.popups[key] = d
        d.protocol("WM_DELETE_WINDOW", wrap(None))
        self.center(d)
        return d

    def close_popup(self, key):
        d = self.popups.pop(key, None)
        if d is not None:
            try:
                d.destroy()
            except Exception:
                pass

    def dialog(self, title, heading=None):
        """A modal rounded dialog (setup, warnings). Returns (window, panel). Call kit.center(window) after filling it."""
        P = self.P
        d = ctk.CTkToplevel(self.root)
        d.title(title)
        d.configure(fg_color=P["bg"])
        d.transient(self.root)
        d.after(150, d.grab_set)
        box = self.frame(d)
        box.pack(fill="both", expand=True, padx=EDGE, pady=EDGE)
        if heading:
            self.label(box, heading, FONT_DIALOG, True).pack(padx=20, pady=(18, 4))
        return d, box

    def center(self, d):
        try:
            d.update_idletasks()
            r = self.root
            x = r.winfo_rootx() + (r.winfo_width() - d.winfo_reqwidth()) // 2
            y = r.winfo_rooty() + (r.winfo_height() - d.winfo_reqheight()) // 3
            d.geometry("+%d+%d" % (max(0, x), max(0, y)))
        except Exception:
            pass

    # ------------------------------------------------------------ menu
    def menu(self, items, anchor_widget):
        """items: [(label, fn), None for a separator, (label, [(sublabel, fn), ...]) for a submenu].
        Pops up under anchor_widget (the Menu button)."""
        P = self.P

        def mk(parent):
            return tk.Menu(parent, tearoff=0, bg=P["panel"], fg=P["text"], activebackground=P["accent"],
                           activeforeground=P["on_accent"], font=("TkDefaultFont", FONT_SMALL))
        m = mk(self.root)
        for it in items:
            if it is None:
                m.add_separator()
            elif isinstance(it[1], list):
                sub = mk(m)
                for lab, fn in it[1]:
                    if fn is None:
                        sub.add_command(label=lab, state="disabled")
                    else:
                        sub.add_command(label=lab, command=fn)
                m.add_cascade(label=it[0], menu=sub)
            else:
                m.add_command(label=it[0], command=it[1])
        m.tk_popup(anchor_widget.winfo_rootx(), anchor_widget.winfo_rooty() + anchor_widget.winfo_height())

    def theme_menu_items(self, on_pick):
        """Submenu items listing every theme by group, with a check mark on the current one."""
        out = []
        for g in themes.GROUPS:
            out.append((g, None))
            for n, v in themes.THEMES.items():
                if v[0] == g:
                    out.append((("   ✓ " if n == self.theme else "      ") + n, lambda n=n: on_pick(n)))
        return out
