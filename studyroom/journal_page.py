"""Journal: one note per study day. Apple-Notes-style list of days on the left, the note on the right.

Notes are Markdown (stored by Store as journal/YYYY-MM-DD.md). The editor shows the Markdown source with
live styling: headings are large, **bold**/*italic*/~~strike~~ are styled, the formatting marks are faded,
and "- [ ]" checklist boxes can be clicked to tick them.
"""
import re
from datetime import date, timedelta

from gi.repository import Adw, Gdk, GLib, Graphene, Gtk, Pango

from . import timeutil as tu
from .deadlines_page import ItemDialog
from .theme import THEMES
from .widgets import ColorDot, label

LIST_RE = re.compile(r"^(\s*)([-*]) (\[[ xX]\] )?")
HEAD_RE = re.compile(r"^(#{1,3}) ")
BOLD_RE = re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*")
ITAL_RE = re.compile(r"(?<![*\w])\*(?=[^\s*])(.+?)(?<=[^\s*])\*(?![*\w])")
STRIKE_RE = re.compile(r"~~(?=\S)(.+?)(?<=\S)~~")
WORD_RE = re.compile(r"[^\W_]+(?:['’][^\W_]+)*")
SAVE_DELAY_MS = 600


def plain(text: str) -> str:
    """Markdown -> plain text, for previews, search and word count."""
    out = []
    for line in text.splitlines():
        line = HEAD_RE.sub("", line)
        line = LIST_RE.sub(lambda m: m.group(1), line)
        line = line.replace("**", "").replace("~~", "")
        line = re.sub(r"(?<![*\w])\*(?=\S)(.+?)(?<=\S)\*(?![*\w])", r"\1", line)
        out.append(line)
    return "\n".join(out)


def word_count(text: str) -> int:
    return len(WORD_RE.findall(plain(text)))


def _line_bounds(buf, it):
    """(line_start_iter, line_end_iter, line_text) for the line containing iter."""
    ls = it.copy()
    ls.set_line_offset(0)
    le = ls.copy()
    if not le.ends_line():
        le.forward_to_line_end()
    return ls, le, buf.get_text(ls, le, True)


class JournalPage(Gtk.Box):
    title = "Journal"

    def __init__(self, win, store):
        super().__init__()
        self.win, self.store = win, store
        self.day = None            # day currently in the editor
        self.extra_days = set()    # days opened via "Go to date" outside the normal range
        self.rows = {}             # day -> (row, preview label)
        self._loading = False
        self._saving = False
        self._last_today = None
        self._save_src = 0
        self._hl_src = 0
        self._range = None
        self._day_start = store.get("day_start")

        # ---------------- header: go to date + today
        self.cal_btn = Gtk.MenuButton(icon_name="x-office-calendar-symbolic", tooltip_text="Go to a date")
        self.cal = Gtk.Calendar()
        self.cal.connect("day-selected", self._cal_picked)
        pop = Gtk.Popover()
        pop.set_child(self.cal)
        self.cal_btn.set_popover(pop)
        today_btn = Gtk.Button(label="Today", tooltip_text="Go to today's note")
        today_btn.connect("clicked", lambda *_: self.open_day(self._today()))
        self.header_start = [self.cal_btn, today_btn]
        self.header_end = []

        # ---------------- left: search + list of days
        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, width_request=290)
        self.search = Gtk.SearchEntry(placeholder_text="Search notes", margin_top=10, margin_bottom=6,
                                      margin_start=10, margin_end=10)
        self.search.connect("search-changed", self._search_changed)
        left.append(self.search)
        self.list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
        self.list.add_css_class("navigation-sidebar")
        self.list.set_header_func(self._header)
        self.list.set_filter_func(self._filter)
        self.list.connect("row-selected", self._row_selected)
        sc = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        sc.set_child(self.list)
        self.list_scroll = sc
        left.append(sc)
        self.no_results = label("No notes match.", css=("dim-label",), xalign=0.5, margin_top=24, visible=False)
        left.append(self.no_results)
        self.append(left)
        self.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))

        # ---------------- right: the note
        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True)
        right.add_css_class("view")
        clamp = Adw.Clamp(maximum_size=780, tightening_threshold=600, vexpand=True)
        ed = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin_top=22, margin_start=24,
                     margin_end=24)
        head = Gtk.Box(spacing=10)
        self.date_lbl = label(css=("title-1",))
        self.rel_lbl = label(css=("caption", "dim-label"), valign=Gtk.Align.CENTER)
        head.append(self.date_lbl)
        head.append(self.rel_lbl)
        ed.append(head)
        self.study_box = Adw.WrapBox(child_spacing=12, line_spacing=4)
        ed.append(self.study_box)
        self.dl_box = Adw.WrapBox(child_spacing=6, line_spacing=4)
        ed.append(self.dl_box)

        ed.append(self._toolbar())

        self.buf = Gtk.TextBuffer()
        self._make_tags()
        self.view = Gtk.TextView(buffer=self.buf, wrap_mode=Gtk.WrapMode.WORD_CHAR, top_margin=6,
                                 bottom_margin=40, left_margin=2, right_margin=2, pixels_below_lines=4,
                                 pixels_inside_wrap=2, vexpand=True)
        self.view.add_css_class("journal-text")
        self.buf.connect("changed", self._changed)
        key = Gtk.EventControllerKey()
        key.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        key.connect("key-pressed", self._key)
        self.view.add_controller(key)
        click = Gtk.GestureClick()
        click.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        click.connect("pressed", self._click)
        self.view.add_controller(click)
        self._shortcuts()

        ov = Gtk.Overlay(vexpand=True)
        tsc = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        tsc.set_child(self.view)
        ov.set_child(tsc)
        self.placeholder = label("Write about your day…", css=("dim-label",), valign=Gtk.Align.START,
                                 halign=Gtk.Align.START, margin_top=6, margin_start=2, can_target=False)
        ov.add_overlay(self.placeholder)
        ed.append(ov)
        clamp.set_child(ed)
        right.append(clamp)

        foot = Gtk.Box(spacing=12, margin_start=24, margin_end=24, margin_top=6, margin_bottom=8)
        self.saved_lbl = label(css=("caption", "dim-label"), hexpand=True)
        self.words_lbl = label(css=("caption", "dim-label", "tnum"))
        foot.append(self.saved_lbl)
        foot.append(self.words_lbl)
        right.append(foot)
        self.append(right)

        store.connect("changed", self._store_changed)
        Adw.StyleManager.get_default().connect("notify::dark", lambda *_: self._style_tags())
        self.view.connect("realize", lambda *_: self._style_tags())
        self._last_today = self._today()
        self.rebuild_list()
        self.open_day(self._today())

    # ================================================================ days / list
    def _today(self):
        return tu.study_day(tu.now(), self.store.get("day_start"))

    def _wanted_range(self):
        today = self._today()
        days = set(self.store.journal) | self.extra_days | {today}
        return min(days), max(days)

    def rebuild_list(self):
        first, last = self._wanted_range()
        self._range = (first, last)
        self.rows = {}
        self.list.remove_all()
        today = self._today()
        d = last
        while d >= first:
            row = Gtk.ListBoxRow()
            row.day = d
            vb = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, margin_top=6, margin_bottom=6,
                         margin_start=4, margin_end=4)
            top = Gtk.Box(spacing=6)
            top.append(label(f"{tu.WEEKDAYS[d.weekday()]}, {tu.ddmmyy(d)}", css=("heading",), hexpand=True))
            if d == today:
                top.append(label("Today", css=("caption", "accent")))
            vb.append(top)
            prev = label(css=("caption", "dim-label"))
            prev.set_ellipsize(Pango.EllipsizeMode.END)
            prev.set_single_line_mode(True)
            vb.append(prev)
            row.set_child(vb)
            self.rows[d] = (row, prev)
            self._update_preview(d)
            self.list.append(row)
            d -= timedelta(days=1)
        if self.day in self.rows:
            self._select_row(self.day)

    def _update_preview(self, d):
        if d not in self.rows:
            return
        _row, prev = self.rows[d]
        text = plain(self.store.journal_text(d))
        first = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
        if first:
            prev.set_label(first)
            prev.set_opacity(1)
        else:
            prev.set_label("No entry")
            prev.set_opacity(0.55)

    def _header(self, row, before):
        d = row.day
        if before is None or (before.day.year, before.day.month) != (d.year, d.month):
            row.set_header(label(f"{tu.MONTHS[d.month - 1].upper()} {d.year}", css=("month-head",),
                                 margin_start=10, margin_bottom=2))
        else:
            row.set_header(None)

    def _filter(self, row):
        q = self.search.get_text().strip().lower()
        if not q:
            return True
        return q in plain(self.store.journal_text(row.day)).lower()

    def _search_changed(self, *_):
        self.flush()
        self.list.invalidate_filter()
        self.list.invalidate_headers()
        q = self.search.get_text().strip().lower()
        any_match = not q or any(q in plain(t).lower() for t in self.store.journal.values())
        self.no_results.set_visible(not any_match)

    def _select_row(self, d):
        row = self.rows[d][0]
        if self.list.get_selected_row() is not row:
            self.list.select_row(row)
        GLib.idle_add(self._scroll_to, row)   # bring it into view once laid out

    def _scroll_to(self, row):
        ok, pt = row.compute_point(self.list, Graphene.Point())
        if ok:
            adj = self.list_scroll.get_vadjustment()
            y = pt.y
            h = row.get_height()
            if y < adj.get_value() or y + h > adj.get_value() + adj.get_page_size():
                adj.set_value(max(0, y - adj.get_page_size() / 3))
        return False

    def _row_selected(self, _lb, row):
        if row is not None and row.day != self.day:
            self.open_day(row.day)

    def _cal_picked(self, cal):
        g = cal.get_date()
        self.cal_btn.popdown()
        self.open_day(date(g.get_year(), g.get_month(), g.get_day_of_month()))

    def open_day(self, d):
        self.flush()
        # A day reached via "Go to date" stays in the list only while it is open or has a note.
        dropped = {x for x in self.extra_days if x != d and x not in self.store.journal}
        self.extra_days -= dropped
        if d not in self.rows:
            self.extra_days.add(d)
        if dropped or d not in self.rows or self._wanted_range() != self._range:
            self.rebuild_list()
        if self.search.get_text():
            self.search.set_text("")
        self.day = d
        self._select_row(d)
        self._loading = True
        self.buf.begin_irreversible_action()
        self.buf.set_text(self.store.journal_text(d))
        self.buf.end_irreversible_action()
        self._loading = False
        self.buf.place_cursor(self.buf.get_end_iter())
        self._highlight()
        self._refresh_header()
        self._update_counts()
        self.saved_lbl.set_label("")
        dt = GLib.DateTime.new_local(d.year, d.month, d.day, 0, 0, 0)
        self.cal.set_date(dt) if hasattr(self.cal, "set_date") else self.cal.select_day(dt)

    # ================================================================ header info
    def _refresh_header(self):
        d = self.day
        st = self.store
        self.date_lbl.set_label(f"{tu.WEEKDAYS_LONG[d.weekday()]}, {tu.ddmmyy(d)}")
        delta = (d - self._today()).days
        self.rel_lbl.set_label({0: "Today", -1: "Yesterday", 1: "Tomorrow"}.get(
            delta, f"In {delta} days" if delta > 0 else f"{-delta} days ago"))

        # study summary for this study day
        while (c := self.study_box.get_first_child()) is not None:
            self.study_box.remove(c)
        a, b = tu.day_bounds(d, st.get("day_start"))
        per = {}
        for s in st.sessions:
            if a <= s["_start"] < b:
                k = st.session_key(s)
                name, color = st.session_display(s)
                e = per.setdefault(k, [name, color, 0])
                e[2] += s["study_seconds"]
        total = sum(e[2] for e in per.values())
        if total:
            self.study_box.append(label(f"{tu.dur(total)} studied", css=("caption", "heading")))
            for name, color, secs in sorted(per.values(), key=lambda e: -e[2]):
                item = Gtk.Box(spacing=5)
                item.append(ColorDot(color, 8))
                item.append(label(f"{name} {tu.dur(secs)}", css=("caption", "dim-label")))
                self.study_box.append(item)
        self.study_box.set_visible(bool(total))

        # deadlines on this date (click to open)
        while (c := self.dl_box.get_first_child()) is not None:
            self.dl_box.remove(c)
        dls = sorted((x for x in st.deadlines if x["date"] == d.isoformat()),
                     key=lambda x: (x["done"], x["time"] or "23:59"))
        for it in dls:
            chip = label(((it["time"] + " ") if it["time"] else "") + it["title"],
                         css=("cal-chip", f"gc-{it['color']}"))
            chip.set_tooltip_text("Deadline — click to open")
            chip.set_cursor(Gdk.Cursor.new_from_name("pointer"))
            if it["done"]:
                chip.add_css_class("done-title")
            g = Gtk.GestureClick()
            g.connect("released", lambda *_a, it=it: ItemDialog(self.win, st, "deadlines", it).present(self.win))
            chip.add_controller(g)
            self.dl_box.append(chip)
        self.dl_box.set_visible(bool(dls))

    # ================================================================ editing / saving
    def _changed(self, _buf):
        self._update_counts()
        if self._loading:
            return
        self.saved_lbl.set_label("Editing…")
        if self._save_src:
            GLib.source_remove(self._save_src)
        self._save_src = GLib.timeout_add(SAVE_DELAY_MS, self._save_timeout)
        if self._hl_src:
            GLib.source_remove(self._hl_src)
        self._hl_src = GLib.timeout_add(80, self._hl_timeout)

    def _hl_timeout(self):
        self._hl_src = 0
        self._highlight()
        return False

    def _save_timeout(self):
        self._save_src = 0
        self.flush()
        return False

    def flush(self):
        """Save the open note now (called on a timer, when switching days and when closing)."""
        if self._save_src:
            GLib.source_remove(self._save_src)
            self._save_src = 0
        if self.day is None:
            return
        text = self.buf.get_text(self.buf.get_start_iter(), self.buf.get_end_iter(), True)
        if text.rstrip("\n") != self.store.journal_text(self.day):
            self._saving = True
            self.store.set_journal(self.day, text)
            self._saving = False
            self._update_preview(self.day)
            self.saved_lbl.set_label("Saved " + tu.hhmm(tu.now()))

    def _update_counts(self):
        text = self.buf.get_text(self.buf.get_start_iter(), self.buf.get_end_iter(), True)
        n = word_count(text)
        self.words_lbl.set_label(f"{n} word{'s' if n != 1 else ''}")
        self.placeholder.set_visible(not text)

    def _store_changed(self, _s, kind):
        if kind == "journal" and not self._saving:
            self.rebuild_list()
        elif kind in ("sessions", "deadlines", "subjects") and self.day is not None:
            self._refresh_header()
        elif kind == "settings":
            if self.store.get("day_start") != self._day_start:
                self._day_start = self.store.get("day_start")
                self.rebuild_list()
            self._style_tags()

    def minute_tick(self):
        """Called every minute: when the study day rolls over, today's row appears."""
        if self._range and self._today() != self._last_today:
            self._last_today = self._today()
            self.rebuild_list()
            if self.day is not None:
                self._refresh_header()

    # ================================================================ markdown styling
    def _make_tags(self):
        b = self.buf
        self.tags = {
            "h1": b.create_tag("h1", scale=1.6, weight=Pango.Weight.BOLD, pixels_above_lines=10),
            "h2": b.create_tag("h2", scale=1.3, weight=Pango.Weight.BOLD, pixels_above_lines=8),
            "h3": b.create_tag("h3", scale=1.12, weight=Pango.Weight.BOLD, pixels_above_lines=6),
            "bold": b.create_tag("bold", weight=Pango.Weight.BOLD),
            "italic": b.create_tag("italic", style=Pango.Style.ITALIC),
            "strike": b.create_tag("strike", strikethrough=True),
            "marker": b.create_tag("marker"),
            "bullet": b.create_tag("bullet", weight=Pango.Weight.BOLD),
            "checkbox": b.create_tag("checkbox", weight=Pango.Weight.BOLD, family="monospace"),
            "done": b.create_tag("done", strikethrough=True),
        }

    def _style_tags(self):
        fg = self.view.get_color()
        dim = Gdk.RGBA()
        dim.red, dim.green, dim.blue, dim.alpha = fg.red, fg.green, fg.blue, 0.38
        done = Gdk.RGBA()
        done.red, done.green, done.blue, done.alpha = fg.red, fg.green, fg.blue, 0.5
        accent = Gdk.RGBA()
        accent.parse(THEMES.get(self.store.get("theme"), THEMES["classic"])[1])
        self.tags["marker"].set_property("foreground-rgba", dim)
        self.tags["done"].set_property("foreground-rgba", done)
        self.tags["bullet"].set_property("foreground-rgba", accent)
        self.tags["checkbox"].set_property("foreground-rgba", accent)

    def _apply(self, tag, a, b):
        self.buf.apply_tag(self.tags[tag], self.buf.get_iter_at_offset(a), self.buf.get_iter_at_offset(b))

    def _highlight(self):
        start, end = self.buf.get_bounds()
        self.buf.remove_all_tags(start, end)
        text = self.buf.get_text(start, end, True)
        off = 0
        for line in text.split("\n"):
            self._hl_line(line, off)
            off += len(line) + 1

    def _hl_line(self, line, off):
        m = HEAD_RE.match(line)
        if m:
            self._apply(f"h{len(m.group(1))}", off, off + len(line))
            self._apply("marker", off, off + m.end())
            return
        body = 0
        m = LIST_RE.match(line)
        if m:
            self._apply("bullet", off + m.start(2), off + m.end(2))
            if m.group(3):
                self._apply("checkbox", off + m.start(3), off + m.start(3) + 3)
                if m.group(3)[1] in "xX":
                    self._apply("done", off + m.end(), off + len(line))
            body = m.end()
        for rx, tag, n in ((BOLD_RE, "bold", 2), (ITAL_RE, "italic", 1), (STRIKE_RE, "strike", 2)):
            for mm in rx.finditer(line, body):
                a, b = off + mm.start(), off + mm.end()
                self._apply(tag, a, b)
                self._apply("marker", a, a + n)
                self._apply("marker", b - n, b)

    # ================================================================ formatting commands
    def _toolbar(self):
        bar = Gtk.Box(spacing=2, margin_top=6, margin_bottom=2)
        items = [
            ("format-text-bold-symbolic", None, "Bold (Ctrl+B)", lambda: self._wrap("**")),
            ("format-text-italic-symbolic", None, "Italic (Ctrl+I)", lambda: self._wrap("*")),
            ("format-text-strikethrough-symbolic", None, "Strikethrough (Ctrl+Shift+X)", lambda: self._wrap("~~")),
            (None, "H1", "Heading (Ctrl+1)", lambda: self._line_prefix("heading", "# ")),
            (None, "H2", "Subheading (Ctrl+2)", lambda: self._line_prefix("heading", "## ")),
            ("view-list-bullet-symbolic", None, "Bulleted list (Ctrl+Shift+8)", lambda: self._line_prefix("list", "- ")),
            ("checkbox-checked-symbolic", None, "Checklist (Ctrl+Shift+L)", lambda: self._line_prefix("list", "- [ ] ")),
        ]
        for icon, text, tip, cb in items:
            b = Gtk.Button(tooltip_text=tip)
            if icon:
                b.set_icon_name(icon)
            else:
                b.set_label(text)
            b.add_css_class("flat")
            b.set_focus_on_click(False)
            b.connect("clicked", lambda _b, cb=cb: (cb(), self.view.grab_focus()))
            bar.append(b)
        return bar

    def _shortcuts(self):
        sc = Gtk.ShortcutController()
        sc.set_scope(Gtk.ShortcutScope.LOCAL)
        for accel, cb in (("<Control>b", lambda: self._wrap("**")), ("<Control>i", lambda: self._wrap("*")),
                          ("<Control><Shift>x", lambda: self._wrap("~~")),
                          ("<Control>1", lambda: self._line_prefix("heading", "# ")),
                          ("<Control>2", lambda: self._line_prefix("heading", "## ")),
                          ("<Control>3", lambda: self._line_prefix("heading", "### ")),
                          ("<Control><Shift>asterisk", lambda: self._line_prefix("list", "- ")),
                          ("<Control><Shift>8", lambda: self._line_prefix("list", "- ")),
                          ("<Control><Shift>l", lambda: self._line_prefix("list", "- [ ] "))):
            trig = Gtk.ShortcutTrigger.parse_string(accel)
            if trig is None:
                continue
            sc.add_shortcut(Gtk.Shortcut.new(trig, Gtk.CallbackAction.new(lambda *_a, cb=cb: (cb(), True)[1])))
        self.view.add_controller(sc)
        find = Gtk.ShortcutController()
        find.set_scope(Gtk.ShortcutScope.MANAGED)
        find.add_shortcut(Gtk.Shortcut.new(Gtk.ShortcutTrigger.parse_string("<Control>f"),
                                           Gtk.CallbackAction.new(lambda *_a: (self.search.grab_focus(), True)[1])))
        self.add_controller(find)

    def _wrap(self, mark):
        buf = self.buf
        n = len(mark)
        buf.begin_user_action()
        sel = buf.get_selection_bounds()
        if sel:
            s, e = sel
            so, eo = s.get_offset(), e.get_offset()
            text = buf.get_text(s, e, True)
            if len(text) >= 2 * n and text.startswith(mark) and text.endswith(mark):
                buf.delete(buf.get_iter_at_offset(eo - n), buf.get_iter_at_offset(eo))
                buf.delete(buf.get_iter_at_offset(so), buf.get_iter_at_offset(so + n))
                buf.select_range(buf.get_iter_at_offset(so), buf.get_iter_at_offset(eo - 2 * n))
            else:
                buf.insert(buf.get_iter_at_offset(eo), mark)
                buf.insert(buf.get_iter_at_offset(so), mark)
                buf.select_range(buf.get_iter_at_offset(so + n), buf.get_iter_at_offset(eo + n))
        else:
            it = buf.get_iter_at_mark(buf.get_insert())
            o = it.get_offset()
            buf.insert(it, mark * 2)
            buf.place_cursor(buf.get_iter_at_offset(o + n))
        buf.end_user_action()

    def _line_prefix(self, kind, prefix):
        """Toggle a line prefix (heading or list marker) on the current line / every selected line."""
        buf = self.buf
        sel = buf.get_selection_bounds()
        if sel:
            first, last = sel[0].get_line(), sel[1].get_line()
        else:
            first = last = buf.get_iter_at_mark(buf.get_insert()).get_line()
        rx = HEAD_RE if kind == "heading" else LIST_RE
        lines = []
        for n in range(first, last + 1):
            ok, it = buf.get_iter_at_line(n)
            if ok:
                lines.append(_line_bounds(buf, it))
        # turn it off only if every line already has exactly this prefix
        def current(text):
            m = rx.match(text)
            return text[:m.end()] if m else None
        all_on = all((current(t) or "").lstrip() == prefix for _s, _e, t in lines if t.strip() or len(lines) == 1)
        buf.begin_user_action()
        for n in range(last, first - 1, -1):
            ok, it = buf.get_iter_at_line(n)
            if not ok:
                continue
            ls, _le, text = _line_bounds(buf, it)
            if not text.strip() and len(lines) > 1:
                continue
            m = rx.match(text)
            indent = m.group(1) if (m and kind == "list") else ""
            if m:
                buf.delete(ls, buf.get_iter_at_offset(ls.get_offset() + m.end()))
                ok, ls = buf.get_iter_at_line(n)
            if not all_on:
                buf.insert(ls, indent + prefix)
        buf.end_user_action()

    def _key(self, _ctrl, keyval, _code, state):
        if keyval not in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            return False
        if state & (Gdk.ModifierType.SHIFT_MASK | Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.ALT_MASK):
            return False
        buf = self.buf
        if buf.get_has_selection():
            return False
        it = buf.get_iter_at_mark(buf.get_insert())
        ls, le, line = _line_bounds(buf, it)
        m = LIST_RE.match(line)
        if not m or it.get_line_offset() < m.end():
            return False
        buf.begin_user_action()
        if not line[m.end():].strip():
            buf.delete(ls, le)          # Enter on an empty item ends the list
        else:
            buf.insert_at_cursor("\n" + m.group(1) + m.group(2) + " " + ("[ ] " if m.group(3) else ""))
        buf.end_user_action()
        self.view.scroll_mark_onscreen(buf.get_insert())
        return True

    def _click(self, _g, n, x, y):
        """Clicking a checklist box ticks / unticks it."""
        if n != 1:
            return
        bx, by = self.view.window_to_buffer_coords(Gtk.TextWindowType.WIDGET, int(x), int(y))
        ok, it = self.view.get_iter_at_location(bx, by)
        if not ok:
            return
        ls, _le, line = _line_bounds(self.buf, it)
        m = LIST_RE.match(line)
        if not m or not m.group(3):
            return
        a = m.start(3)
        if not a <= it.get_line_offset() <= a + 2:
            return
        buf = self.buf
        ci = buf.get_iter_at_offset(ls.get_offset() + a + 1)
        ce = ci.copy()
        ce.forward_char()
        buf.begin_user_action()
        buf.delete(ci, ce)
        buf.insert(ci, " " if line[a + 1] in "xX" else "x")
        buf.end_user_action()
