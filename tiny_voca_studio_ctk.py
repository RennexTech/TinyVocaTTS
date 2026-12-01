"""
tiny_voca_studio_ctk.py  -  Tiny Voca Studio Pro, CustomTkinter edition

Same app as tiny_voca_studio.py (same engines, cleaner, chunker, player, voice packs,
follow-along, undo, auto mode) with a CustomTkinter GUI and a patched colour palette.

Needs:  tiny_voca_studio.py in the same folder (engine + text tools are imported from it)
        pip install customtkinter      (inside the same .venv)
Run:    python tiny_voca_studio_ctk.py
"""
import bisect
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path
import tkinter as tk
from tkinter import ttk, messagebox, filedialog

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

APP_NAME = 'Tiny Voca Studio Pro  (CTk)'
SETTINGS_FILE = ROOT / 'tinyvoca_ctk_settings.json'
SESSION_FILE = ROOT / 'tinyvoca_ctk_session.json'
NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)

# ============================================================
#  COLOUR PATCH  -  the fix for "can't read the red in dark mode"
#
#  Root cause: ONE red (accent) was used for BOTH fills (buttons) and TEXT (title,
#  "generating" rows).  #e11d48 on #171014 is only ~3.6:1, too dim for text.
#  Fix: fills keep a strong red, text uses a separate light rose (accent_text), and the
#  button label on the bright fill is dark so it stays readable.
#
#  Keys match DARK / LIGHT in tiny_voca_studio.py, so the same dict works there too:
#      DARK.update(DARK_PATCH)      # paste right after the LIGHT = dict(...) block
#  (accent_text is new; in the tkinter app use P['accent_text'] for Title.TLabel and the
#   'generating' tree tag instead of P['accent'].)
# ============================================================
DARK_PATCH = dict(
    bg='#171014', surface='#241a22', surface2='#3a2733', border='#6b4658',
    fg='#fff3f6', muted='#d1b5c0',
    accent='#f43f5e', accent_hover='#fb7185', accent_fg='#1a0a10',
    accent_text='#ff9bb0',
    text_bg='#120c0f', select='#7a2a40', hl='#6b5416',
    ok='#6ee7a0', err='#ff9a9a', warn='#fde047',
)
LIGHT_PATCH = dict(accent_text='#be123c')


def load_palette():
    import tiny_voca_studio as tv
    return {'dark': {**tv.DARK, **DARK_PATCH}, 'light': {**tv.LIGHT, **LIGHT_PATCH}}


def _fatal(msg):
    try:
        r = tk.Tk()
        r.withdraw()
        messagebox.showerror(f'{APP_NAME} crashed', msg[-1800:])
        r.destroy()
    except Exception:
        pass


try:
    import customtkinter as ctk
    import tiny_voca_studio as tv
except ImportError as _e:
    _fatal(f'Missing: {_e}\n\nInstall inside the venv:\n  python -m pip install customtkinter\n'
           'and keep tiny_voca_studio.py next to this file.')
    sys.exit(1)

PALETTE = load_palette()


def C(key):
    """(light, dark) colour tuple: CustomTkinter switches it by itself with the appearance mode."""
    return (PALETTE['light'][key], PALETTE['dark'][key])


# ============================================================
#  ENGINE HUB  (replaces the ttk Backend; uses the engines from tiny_voca_studio)
# ============================================================
class EngineHub:
    max_chars = 240
    gap_sentence = 0.14
    gap_para = 0.55
    default_voice = 'F2'

    def __init__(self, app):
        self.app = app
        self.ready = threading.Event()
        self.engine = None
        self.engines = {}
        self.loading = False
        saved = app.cfg.get('pack')
        if saved not in tv.PACKS:
            saved = 'classic' if tv.Backend.voca64_missing() else 'voca64'
        self.pack = saved

    @staticmethod
    def short(voice):
        return re.sub(r'[^\w\-]', '', voice)

    def start(self):
        if self.loading:
            return
        self.loading = True
        self.ready.clear()
        app = self.app
        app.engine_lbl.configure(text='Engine: loading ...', text_color=C('muted'))
        app.reload_btn.configure(state='disabled')
        app.bench_btn.configure(state='disabled')
        app.set_status('Loading model ...')
        threading.Thread(target=self._load, args=(int(app.threads_var.get()),),
                         daemon=True).start()

    def _load(self, threads):
        app = self.app
        try:
            pack = self.pack
            missing = [str(p.relative_to(ROOT)) for p in
                       (tv.MODEL, tv.PHONEMIZER_DIR / 'lexicon.tsv') if not p.exists()]
            if missing:
                raise FileNotFoundError('Model files missing: ' + ', '.join(missing) +
                                        '\n\nRun tinyvoca_pro.bat once (visible) to download them.')
            if pack == 'voca64':
                miss = tv.Backend.voca64_missing()
                if miss:
                    raise FileNotFoundError('The Voca64 pack is not installed yet. Missing: ' +
                                            ', '.join(miss) + '\n\nRun tinyvoca_pro.bat once.')
            app.set_status('Importing runtime ...')
            tv.import_runtime()
            if self.engine is None:
                if pack == 'voca64':
                    self.engine = tv.DesignedVocaEngine(tv.DV_MODEL, status=app.set_status)
                else:
                    self.engine = tv.TinyVocaEngine(tv.MODEL, status=app.set_status)
                self.engines[pack] = self.engine
            eng = self.engine
            eng.load(max(1, threads))

            def ready():
                prefer = app.cfg.get('voice_' + pack) or (
                    eng.voice_ids[0] if pack == 'voca64' and eng.voice_ids
                    else app.cfg.get('voice', self.default_voice))
                app.fill_voices(eng.voice_ids, eng.voice_labels, prefer)
                self.ready.set()
                self.paint_label()
                app.status.set(f'{tv.PACKS[pack].split()[0]} ready on CPU ({eng.threads} threads), '
                               f'{len(eng.voice_ids)} voices.')
            app.ui(ready)
        except Exception as e:
            err = str(e)

            def failed():
                app.engine_lbl.configure(text='Engine: failed', text_color=C('err'))
                app.status.set('Model failed to load. Fix it, then Apply / reload.')
                messagebox.showerror('Model error', err[-1500:])
                if self.pack != 'classic':
                    self.engines.pop(self.pack, None)
                    self.pack = 'classic'
                    self.engine = self.engines.get('classic')
                    app.pack_var.set(list(tv.PACKS.values())[0])
                    app._save_cfg()
                    app.after(300, self.start)
            app.ui(failed)
        finally:
            def done():
                self.loading = False
                app.reload_btn.configure(state='normal')
                app.bench_btn.configure(state='normal')
            app.ui(done)

    def paint_label(self):
        if not self.ready.is_set() or not self.engine:
            return
        n = self.engine.threads
        self.app.engine_lbl.configure(
            text=f'Engine: CPU {self.engine.kind}, {n} thread' + ('s' if n != 1 else ''),
            text_color=C('ok'))

    def synth(self, text, voice, speed):
        app = self.app
        wave, sr = self.engine.create(text, voice=voice, speed=speed, pitch=app.pitch_st,
                                      prange=app.prange, gap=self.gap_sentence)
        a = tv.np.clip(wave, -1.0, 1.0)
        return (a * 32767).astype('<i2').tobytes(), int(sr)


# ============================================================
#  APP
# ============================================================
class Studio(ctk.CTk):
    def __init__(self):
        theme = self._load_cfg().get('theme', 'dark')
        ctk.set_appearance_mode(theme)
        ctk.set_default_color_theme('dark-blue')
        super().__init__()
        self.title(APP_NAME)
        self.geometry('1240x900')
        self.minsize(1040, 740)

        self.cfg = self._load_cfg()
        self.dark = theme == 'dark'
        self.P = PALETTE['dark' if self.dark else 'light']
        self.ffmpeg = tv.find_ffmpeg()
        self.out_dir = Path(self.cfg.get('output') or (ROOT / 'output'))
        self.parts = []
        self.sel = None
        self.player = tv.Player()
        self.player_part = None
        self.jobs_q = queue.Queue()
        self.ui_q = queue.Queue()
        self.pending = 0
        self._batch_total = self._batch_done = 0
        self._dragging = False
        self._hl_idx = None
        self._loading_audio = False
        self._trash = []
        self._trash_after = None
        self._save_after = None
        self._tot_after = None
        self._merging = False
        self.menus = []

        self.speed_val = float(self.cfg.get('speed', 1.0))
        self.pitch_st = float(self.cfg.get('pitch', 0.0))
        self.prange = float(self.cfg.get('prange', 1.0))
        cores = os.cpu_count() or 1
        self.threads_var = tk.StringVar(value=str(int(self.cfg.get('threads', min(4, cores)))))
        self.status = tk.StringVar(value='Starting ...')
        self.mp3 = tk.BooleanVar(value=bool(self.cfg.get('mp3', True)) and bool(self.ffmpeg))
        self.auto_clean = tk.BooleanVar(value=bool(self.cfg.get('auto_clean', True)))
        self.run_mode = tk.StringVar(value='auto' if self.cfg.get('run_mode') == 'auto' else 'manual')
        self.replace_old = tk.BooleanVar(value=bool(self.cfg.get('replace_old', True)))
        self.follow = tk.BooleanVar(value=bool(self.cfg.get('follow', True)))
        self.autonext = tk.BooleanVar(value=bool(self.cfg.get('autonext', False)))
        self.remember = tk.BooleanVar(value=bool(self.cfg.get('remember', True)))
        self.volume = tk.DoubleVar(value=float(self.cfg.get('volume', 0.9)))
        self.voice_var = tk.StringVar()
        self.voice_ids, self.voice_labels = [], []
        self.pack_var = tk.StringVar()

        self.f_ui = ctk.CTkFont(family='Segoe UI', size=13)
        self.f_bold = ctk.CTkFont(family='Segoe UI', size=13, weight='bold')
        self.f_small = ctk.CTkFont(family='Segoe UI', size=12)
        self.f_title = ctk.CTkFont(family='Georgia', size=24, weight='bold', slant='italic')
        self.f_text_size = int(self.cfg.get('text_size', 14))
        self.f_text = ctk.CTkFont(family='Georgia', size=self.f_text_size)

        self.hub = EngineHub(self)
        self._build_ui()
        self._restyle()
        self._load_session()
        self._paint_run_mode()
        self.player.set_volume(self.volume.get())

        self.protocol('WM_DELETE_WINDOW', self._on_close)
        self._bind_keys()
        threading.Thread(target=self._worker, daemon=True).start()
        self.after(80, self._pump)
        self.after(200, self._tick)
        self.hub.start()
        self.set_status('Paste text, then Generate (Ctrl+Enter).')

    # ---------- settings ----------
    @staticmethod
    def _load_cfg():
        try:
            return json.loads(SETTINGS_FILE.read_text(encoding='utf-8'))
        except Exception:
            return {}

    def _save_cfg(self):
        try:
            hub = self.hub
            self.cfg.update(theme='dark' if self.dark else 'light', voice=self.voice_id(),
                            speed=round(self.speed_val, 2), mp3=self.mp3.get(),
                            auto_clean=self.auto_clean.get(), run_mode=self.run_mode.get(),
                            replace_old=self.replace_old.get(), follow=self.follow.get(),
                            autonext=self.autonext.get(), remember=self.remember.get(),
                            volume=round(self.volume.get(), 2), output=str(self.out_dir),
                            threads=int(self.threads_var.get() or 1), pack=hub.pack,
                            pitch=self.pitch_st, prange=self.prange,
                            text_size=self.f_text_size)
            if hub.ready.is_set() and hub.engine is not None:
                self.cfg['voice_' + hub.pack] = self.voice_id()
            SETTINGS_FILE.write_text(json.dumps(self.cfg, indent=2), encoding='utf-8')
        except Exception:
            pass

    @property
    def clean_opts(self):
        o = dict(tv.CLEAN_DEFAULTS)
        o.update(self.cfg.get('clean', {}))
        return o

    def _on_close(self):
        if self.pending and not messagebox.askyesno(
                'Still generating', f'{self.pending} job(s) still running or queued.\nQuit anyway?'):
            return
        self._sync()
        self._save_cfg()
        self._save_session()
        try:
            self.player.stop()
        except Exception:
            pass
        self.destroy()

    def report_callback_exception(self, exc, val, tb):
        messagebox.showerror(f'{APP_NAME} error',
                             ''.join(traceback.format_exception(exc, val, tb))[-1500:])

    # ---------- widget factories ----------
    def btn(self, parent, text, cmd, kind='n', width=None, **kw):
        look = {
            'n': dict(fg_color=C('surface2'), hover_color=C('border'), text_color=C('fg')),
            'a': dict(fg_color=C('accent'), hover_color=C('accent_hover'),
                      text_color=C('accent_fg'), font=self.f_bold),
            'g': dict(fg_color='transparent', hover_color=C('surface2'), text_color=C('muted')),
            'd': dict(fg_color=C('surface2'), hover_color=C('err'), text_color=C('err'),
                      border_width=1, border_color=C('err'), font=self.f_bold),
        }[kind]
        look.setdefault('font', self.f_ui)
        look.update(kw)
        if width:
            look['width'] = width
        return ctk.CTkButton(parent, text=text, command=cmd, corner_radius=8, **look)

    def lbl(self, parent, text='', muted=False, bold=False, **kw):
        return ctk.CTkLabel(parent, text=text, text_color=C('muted' if muted else 'fg'),
                            font=self.f_bold if bold else (self.f_small if muted else self.f_ui),
                            **kw)

    def slider(self, parent, lo, hi, value, cmd, width=150):
        s = ctk.CTkSlider(parent, from_=lo, to=hi, width=width, command=cmd,
                          fg_color=C('surface2'), progress_color=C('accent'),
                          button_color=C('accent'), button_hover_color=C('accent_hover'))
        s.set(value)
        return s

    def menu(self):
        m = tk.Menu(self, tearoff=0)
        self.menus.append(m)
        return m

    def optmenu(self, parent, var, values, cmd=None, width=200):
        return ctk.CTkOptionMenu(parent, variable=var, values=values or [''], command=cmd,
                                 width=width, font=self.f_ui, dropdown_font=self.f_ui,
                                 fg_color=C('surface2'), button_color=C('border'),
                                 button_hover_color=C('accent'), text_color=C('fg'),
                                 dropdown_fg_color=C('surface'), dropdown_text_color=C('fg'),
                                 dropdown_hover_color=C('select'), dynamic_resizing=False)

    def check(self, parent, text, var, cmd=None):
        return ctk.CTkCheckBox(parent, text=text, variable=var, command=cmd, font=self.f_small,
                               text_color=C('fg'), fg_color=C('accent'),
                               hover_color=C('accent_hover'), border_color=C('border'),
                               checkmark_color=C('accent_fg'), checkbox_width=20,
                               checkbox_height=20)

    # ---------- UI ----------
    def _build_ui(self):
        self.configure(fg_color=C('bg'))
        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)

        head = ctk.CTkFrame(self, fg_color='transparent')
        head.grid(row=0, column=0, sticky='ew', padx=20, pady=(12, 8))
        head.columnconfigure(1, weight=1)
        ctk.CTkLabel(head, text=tv.APP_NAME, font=self.f_title,
                     text_color=C('accent_text')).grid(row=0, column=0, sticky='w')
        self.lbl(head, tv.SUBTITLE + '   \u00b7   CustomTkinter', muted=True).grid(
            row=0, column=1, sticky='w', padx=14, pady=(8, 0))
        seg = ctk.CTkFrame(head, fg_color='transparent')
        seg.grid(row=0, column=2, padx=(0, 14))
        self.manual_btn = self.btn(seg, 'MANUAL', lambda: self._set_run_mode('manual'), width=100)
        self.manual_btn.pack(side='left', padx=(0, 4))
        self.auto_btn = self.btn(seg, 'AUTOMATIC', lambda: self._set_run_mode('auto'), width=120)
        self.auto_btn.pack(side='left')
        self.theme_btn = self.btn(head, '', self._toggle_theme, 'g', width=100)
        self.theme_btn.grid(row=0, column=3, padx=(0, 6))
        self.menu_btn = self.btn(head, 'Menu', self._popup_main, 'g', width=70)
        self.menu_btn.grid(row=0, column=4)

        mm = self.main_menu = self.menu()
        mm.add_command(label='Open output folder', command=self._open_output)
        mm.add_command(label='Change output folder ...', command=self._change_output)
        mm.add_command(label='Merge all audio into one file ...', command=self.merge_all_audio)
        mm.add_separator()
        mm.add_command(label='Bigger text    Ctrl++', command=lambda: self.zoom_text(1))
        mm.add_command(label='Smaller text    Ctrl+-', command=lambda: self.zoom_text(-1))
        mm.add_separator()
        mm.add_command(label='Delete all parts ...', command=self.delete_all_parts)
        mm.add_command(label='Undo last delete', command=self.undo_delete)
        mm.add_separator()
        mm.add_checkbutton(label='Remember parts between sessions', variable=self.remember,
                           command=self._save_cfg)
        mm.add_command(label='Forget saved parts', command=self._forget_session)
        mm.add_separator()
        mm.add_command(label='Keyboard shortcuts', command=self._show_shortcuts)

        body = ctk.CTkFrame(self, fg_color='transparent')
        body.grid(row=1, column=0, sticky='nsew', padx=16, pady=(0, 4))
        body.columnconfigure(1, weight=1)
        body.rowconfigure(0, weight=1)
        self.side = ctk.CTkFrame(body, fg_color='transparent', width=350)
        self.side.grid(row=0, column=0, sticky='ns', padx=(0, 12))
        self.side.grid_propagate(False)
        self.editor = ctk.CTkFrame(body, fg_color='transparent')
        self.editor.grid(row=0, column=1, sticky='nsew')
        self._build_side()
        self._build_editor()
        self._build_player()
        self._build_status()

    def _build_side(self):
        s = self.side
        s.columnconfigure(0, weight=1)
        s.rowconfigure(1, weight=1)
        top = ctk.CTkFrame(s, fg_color='transparent')
        top.grid(row=0, column=0, sticky='ew', pady=(0, 6))
        top.columnconfigure(0, weight=1)
        self.lbl(top, 'Parts', bold=True).grid(row=0, column=0, sticky='w')
        self.count_lbl = self.lbl(top, muted=True)
        self.count_lbl.grid(row=0, column=1, sticky='e')
        self.total_lbl = self.lbl(top, muted=True)
        self.total_lbl.grid(row=1, column=0, columnspan=2, sticky='w')

        box = ctk.CTkFrame(s, fg_color=C('surface'), corner_radius=10, border_width=1,
                           border_color=C('border'))
        box.grid(row=1, column=0, sticky='nsew')
        box.columnconfigure(0, weight=1)
        box.rowconfigure(0, weight=1)
        self.tree = ttk.Treeview(box, columns=('n', 'name', 'words', 'status'),
                                 show='headings', selectmode='extended')
        for col, text, w, st, anc in (('n', '#', 34, False, 'w'), ('name', 'Starts with', 110, True, 'w'),
                                      ('words', 'Words', 56, False, 'e'),
                                      ('status', 'Status', 92, False, 'w')):
            self.tree.heading(col, text=text, anchor=anc)
            self.tree.column(col, width=w, stretch=st, anchor=anc)
        self.tree.grid(row=0, column=0, sticky='nsew', padx=(6, 0), pady=6)
        sb = ctk.CTkScrollbar(box, command=self.tree.yview, button_color=C('border'),
                              button_hover_color=C('accent'))
        sb.grid(row=0, column=1, sticky='ns', padx=(0, 4), pady=6)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.bind('<<TreeviewSelect>>', self._on_tree_select)
        self.tree.bind('<Double-1>', lambda e: self.listen_selected())
        self.tree.bind('<Delete>', lambda e: (self.delete_selected(), 'break')[1])
        self.tree.bind('<Control-a>', lambda e: (self.select_all_parts(), 'break')[1])
        self.tree.bind('<Button-3>', self._tree_menu)

        cm = self.part_ctx = self.menu()
        cm.add_command(label='Listen', command=self.listen_selected)
        cm.add_command(label='Generate', command=self.generate_targets)
        cm.add_separator()
        cm.add_command(label='Duplicate', command=self.duplicate_part)
        cm.add_command(label='Merge selected (or with next)', command=self.merge_parts)
        cm.add_command(label='Move up    Alt+Up', command=lambda: self.move_parts(-1))
        cm.add_command(label='Move down    Alt+Down', command=lambda: self.move_parts(1))
        cm.add_separator()
        cm.add_command(label='Show audio in folder', command=self.reveal_selected_audio)
        cm.add_command(label='Delete audio only ...', command=self.delete_selected_audio)
        cm.add_command(label='Delete part ...    Del', command=self.delete_selected)

        mo = self.more_menu = self.menu()
        mo.add_command(label='Select all parts    Ctrl+A', command=self.select_all_parts)
        mo.add_command(label='Split part at cursor', command=self.split_at_cursor)
        mo.add_separator()
        mo.add_command(label='Generate parts without audio', command=self.generate_missing)
        mo.add_command(label='Retry failed parts', command=self.retry_failed)
        mo.add_separator()
        mo.add_command(label='Delete audio of selected parts ...', command=self.delete_selected_audio)
        mo.add_command(label='Delete finished parts ...', command=self.delete_finished)
        mo.add_command(label='Delete empty parts', command=self.delete_empty)
        mo.add_command(label='Delete all parts ...', command=self.delete_all_parts)
        mo.add_command(label='Undo last delete', command=self.undo_delete)

        b = ctk.CTkFrame(s, fg_color='transparent')
        b.grid(row=2, column=0, sticky='ew', pady=(8, 0))
        for c in range(3):
            b.columnconfigure(c, weight=1, uniform='sb')
        grid = [(self.btn(b, 'Add part', self.add_part), 0, 0, 1),
                (self.btn(b, 'Duplicate', self.duplicate_part), 0, 1, 1),
                (self.btn(b, 'Delete', self.delete_selected), 0, 2, 1),
                (self.btn(b, 'Move up', lambda: self.move_parts(-1)), 1, 0, 1),
                (self.btn(b, 'Move down', lambda: self.move_parts(1)), 1, 1, 1),
                (self.btn(b, 'Merge', self.merge_parts), 1, 2, 1)]
        self.more_btn = self.btn(b, 'More  \u25be', self._popup_more)
        grid.append((self.more_btn, 2, 0, 1))
        grid.append((self.btn(b, 'Generate all', self.generate_all, 'a', height=34), 2, 1, 2))
        grid.append((self.btn(b, 'Delete ALL parts + audio', self.delete_everything, 'd',
                              height=32), 3, 0, 3))
        for w, r, c, sp in grid:
            w.grid(row=r, column=c, columnspan=sp, sticky='ew', padx=2,
                   pady=(10 if r == 3 else 0, 6))

    def _build_editor(self):
        e = self.editor
        e.columnconfigure(0, weight=1)
        e.rowconfigure(2, weight=1)

        card = ctk.CTkFrame(e, fg_color=C('surface'), corner_radius=10, border_width=1,
                            border_color=C('border'))
        card.grid(row=0, column=0, sticky='ew', pady=(0, 8))
        card.columnconfigure(0, weight=1)
        inner = ctk.CTkFrame(card, fg_color='transparent')
        inner.grid(row=0, column=0, sticky='ew', padx=14, pady=12)
        inner.columnconfigure(1, weight=1)

        self.lbl(inner, 'Voice').grid(row=0, column=0, sticky='w')
        self.voice_menu = self.optmenu(inner, self.voice_var, [''], cmd=lambda v: self._save_cfg(),
                                       width=320)
        self.voice_menu.grid(row=0, column=1, sticky='ew', padx=(10, 20))
        self.lbl(inner, 'Speed').grid(row=0, column=2, sticky='w')
        self.speed_sl = self.slider(inner, 0.6, 1.6, self.speed_val, self._on_speed)
        self.speed_sl.grid(row=0, column=3, padx=10)
        self.speed_lbl = self.lbl(inner, muted=True, width=48)
        self.speed_lbl.grid(row=0, column=4)

        eng = ctk.CTkFrame(inner, fg_color='transparent')
        eng.grid(row=1, column=0, columnspan=5, sticky='ew', pady=(10, 0))
        eng.columnconfigure(8, weight=1)
        cores = os.cpu_count() or 1
        self.lbl(eng, 'Threads').grid(row=0, column=0, sticky='w')
        self.threads_menu = self.optmenu(eng, self.threads_var, [str(i) for i in range(1, cores + 1)],
                                         width=70)
        self.threads_menu.grid(row=0, column=1, padx=(8, 14))
        self.reload_btn = self.btn(eng, 'Apply / reload', self._reload, width=120)
        self.reload_btn.grid(row=0, column=2, padx=(0, 8))
        self.bench_btn = self.btn(eng, 'Benchmark', self._run_benchmark, width=100)
        self.bench_btn.grid(row=0, column=3)
        self.engine_lbl = self.lbl(eng, 'Engine: loading ...', muted=True)
        self.engine_lbl.grid(row=0, column=8, sticky='e')

        self.lbl(eng, 'Pitch').grid(row=1, column=0, sticky='w', pady=(10, 0))
        self.pitch_sl = self.slider(eng, -6, 6, self.pitch_st, self._on_pitch)
        self.pitch_sl.grid(row=1, column=1, columnspan=2, sticky='w', padx=(8, 8), pady=(10, 0))
        self.pitch_lbl = self.lbl(eng, muted=True, width=60)
        self.pitch_lbl.grid(row=1, column=3, sticky='w', pady=(10, 0))
        self.lbl(eng, 'Expression').grid(row=1, column=4, sticky='w', padx=(14, 0), pady=(10, 0))
        self.range_sl = self.slider(eng, 0.5, 1.5, self.prange, self._on_range)
        self.range_sl.grid(row=1, column=5, columnspan=2, sticky='w', padx=(8, 8), pady=(10, 0))
        self.range_lbl = self.lbl(eng, muted=True, width=48)
        self.range_lbl.grid(row=1, column=7, sticky='w', pady=(10, 0))
        self.btn(eng, 'Reset', self._reset_voice, width=70).grid(row=1, column=8, sticky='e',
                                                                  pady=(10, 0))

        self.lbl(eng, 'Voice pack').grid(row=2, column=0, sticky='w', pady=(10, 0))
        packs = list(tv.PACKS.values())
        self.pack_var.set(tv.PACKS[self.hub.pack])
        self.pack_menu = self.optmenu(eng, self.pack_var, packs, cmd=self._on_pack, width=380)
        self.pack_menu.grid(row=2, column=1, columnspan=5, sticky='w', padx=(8, 0), pady=(10, 0))

        opts = ctk.CTkFrame(inner, fg_color='transparent')
        opts.grid(row=2, column=0, columnspan=5, sticky='w', pady=(12, 0))
        cb = self.check(opts, 'Save as MP3' if self.ffmpeg else 'WAV only (no ffmpeg)', self.mp3)
        cb.grid(row=0, column=0)
        if not self.ffmpeg:
            cb.configure(state='disabled')
        self.check(opts, 'Auto-clean on paste', self.auto_clean).grid(row=0, column=1, padx=(20, 0))
        self.check(opts, 'Replace old audio when regenerating', self.replace_old).grid(
            row=0, column=2, padx=(20, 0))

        meta = ctk.CTkFrame(e, fg_color='transparent')
        meta.grid(row=1, column=0, sticky='ew', pady=(0, 4))
        meta.columnconfigure(0, weight=1)
        self.part_lbl = self.lbl(meta, bold=True)
        self.part_lbl.grid(row=0, column=0, sticky='w')
        self.stats_lbl = self.lbl(meta, muted=True)
        self.stats_lbl.grid(row=0, column=1, sticky='e')

        self.text = ctk.CTkTextbox(e, font=self.f_text, wrap='word', undo=True, corner_radius=10,
                                   border_width=1, border_color=C('border'),
                                   fg_color=C('text_bg'), text_color=C('fg'),
                                   scrollbar_button_color=C('border'),
                                   scrollbar_button_hover_color=C('accent'))
        self.text.grid(row=2, column=0, sticky='nsew')
        self.tb = self.text._textbox                      # raw tk.Text: tags, marks, offsets
        self.tb.configure(spacing1=2, spacing2=5, spacing3=6, padx=14, pady=10)
        self.tb.tag_configure('reading')
        self.tb.bind('<<Paste>>', self._on_paste)
        self.tb.bind('<<Modified>>', self._on_modified)
        self.tb.bind('<Control-a>', self._select_all)
        self.tb.bind('<Control-Button-1>', self._ctrl_click)
        self.tb.bind('<Button-3>', self._context_menu)
        self.tb.bind('<Control-MouseWheel>', lambda ev: (self.zoom_text(1 if ev.delta > 0 else -1),
                                                         'break')[1])
        self.ctx = self.menu()
        for lab, ev in (('Cut', '<<Cut>>'), ('Copy', '<<Copy>>'), ('Paste', '<<Paste>>')):
            self.ctx.add_command(label=lab, command=lambda v=ev: self.tb.event_generate(v))
        self.ctx.add_separator()
        self.ctx.add_command(label='Select all', command=self._select_all)

        act = ctk.CTkFrame(e, fg_color='transparent')
        act.grid(row=3, column=0, sticky='ew', pady=(8, 0))
        act.columnconfigure(5, weight=1)
        pm = self.paste_menu = self.menu()
        pm.add_command(label='Paste clean at cursor    Ctrl+V', command=self.paste_cursor)
        pm.add_command(label='Replace everything with clipboard    Ctrl+Shift+V',
                       command=self.paste_replace)
        pm.add_command(label='Paste as a new part    Ctrl+N', command=self.paste_new_part)
        pm.add_command(label='Paste and split into parts ...', command=self.paste_split)
        pm.add_separator()
        pm.add_command(label='Load .txt file into this part ...', command=self.load_txt)
        pm.add_command(label='Load .txt file and split into parts ...', command=self.load_txt_split)
        cl = self.clean_menu = self.menu()
        cl.add_command(label='Clean this part now', command=self.clean_box)
        cl.add_command(label='Cleaning options ...', command=self.open_clean_options)
        cl.add_command(label='Pronunciation / replacements ...', command=self.open_replacements)
        tm = self.text_menu = self.menu()
        tm.add_command(label='Save this part as .txt ...', command=self.save_part_txt)
        tm.add_command(label='Save all parts as one .txt ...', command=self.save_all_txt)
        tm.add_separator()
        tm.add_command(label='Bigger text    Ctrl++', command=lambda: self.zoom_text(1))
        tm.add_command(label='Smaller text    Ctrl+-', command=lambda: self.zoom_text(-1))
        tm.add_command(label='Reset text size    Ctrl+0', command=lambda: self.zoom_text(0))

        def popper(button, menu):
            return lambda: menu.tk_popup(button.winfo_rootx(),
                                         button.winfo_rooty() + button.winfo_height())
        b = self.btn(act, 'Paste \u25be', None, width=76)
        b.configure(command=popper(b, pm)); b.grid(row=0, column=0, padx=(0, 5))
        b = self.btn(act, 'Clean \u25be', None, width=76)
        b.configure(command=popper(b, cl)); b.grid(row=0, column=1, padx=(0, 5))
        b = self.btn(act, 'Text \u25be', None, width=70)
        b.configure(command=popper(b, tm)); b.grid(row=0, column=2, padx=(0, 5))
        self.btn(act, 'Split ...', self.split_current, width=70).grid(row=0, column=3, padx=(0, 5))
        self.btn(act, 'Clear', self._clear, width=60).grid(row=0, column=4)
        self.btn(act, 'Listen', self.listen_selected, width=76).grid(row=0, column=6, padx=(0, 6))
        self.btn(act, 'Generate', self.generate_selected, 'a', width=100).grid(row=0, column=7)

        pr = ctk.CTkFrame(e, fg_color='transparent')
        pr.grid(row=4, column=0, sticky='ew', pady=(8, 0))
        pr.columnconfigure(0, weight=1)
        self.pbar = ctk.CTkProgressBar(pr, progress_color=C('accent'), fg_color=C('surface2'),
                                       height=10)
        self.pbar.grid(row=0, column=0, sticky='ew', padx=(0, 10))
        self.pbar.set(0)
        self.prog_lbl = self.lbl(pr, muted=True, width=260, anchor='w')
        self.prog_lbl.grid(row=0, column=1, padx=(0, 8))
        self.btn(pr, 'Cancel', self.cancel_selected, width=70).grid(row=0, column=2)

    def _build_player(self):
        pl = ctk.CTkFrame(self, fg_color=C('surface'), corner_radius=10, border_width=1,
                          border_color=C('border'))
        pl.grid(row=2, column=0, sticky='ew', padx=16, pady=(4, 8))
        pl.columnconfigure(0, weight=1)
        top = ctk.CTkFrame(pl, fg_color='transparent')
        top.grid(row=0, column=0, sticky='ew', padx=14, pady=(10, 0))
        top.columnconfigure(0, weight=1)
        self.now_lbl = self.lbl(top, 'Nothing loaded')
        self.now_lbl.grid(row=0, column=0, sticky='w')
        self.check(top, 'Follow along', self.follow, self._save_cfg).grid(row=0, column=1)
        self.check(top, 'Auto-play next part', self.autonext, self._save_cfg).grid(
            row=0, column=2, padx=(14, 18))
        self.lbl(top, 'Volume', muted=True).grid(row=0, column=3)
        self.vol_sl = self.slider(top, 0, 1, self.volume.get(), self._on_volume, width=100)
        self.vol_sl.grid(row=0, column=4, padx=(8, 0))

        row = ctk.CTkFrame(pl, fg_color='transparent')
        row.grid(row=1, column=0, sticky='ew', padx=14, pady=(8, 10))
        row.columnconfigure(10, weight=1)
        col = 0
        for label, d in (('-30s', -30), ('-10s', -10), ('-5s', -5)):
            self.btn(row, label, lambda x=d: self.skip(x), width=44, height=30).grid(
                row=0, column=col, padx=(0, 3)); col += 1
        self.play_btn = self.btn(row, 'Play', self.toggle_play, 'a', width=70, height=30)
        self.play_btn.grid(row=0, column=col, padx=(6, 3)); col += 1
        self.btn(row, 'Stop', self.stop_play, width=50, height=30).grid(row=0, column=col,
                                                                        padx=(0, 6)); col += 1
        for label, d in (('+5s', 5), ('+10s', 10), ('+30s', 30)):
            self.btn(row, label, lambda x=d: self.skip(x), width=44, height=30).grid(
                row=0, column=col, padx=(3, 0)); col += 1
        self.time_lbl = self.lbl(row, '00:00', muted=True, width=56)
        self.time_lbl.grid(row=0, column=col, padx=(12, 2))
        self.seek = self.slider(row, 0, 1, 0, self._seek_cmd, width=200)
        self.seek.grid(row=0, column=10, sticky='ew', padx=4)
        self.seek.bind('<ButtonPress-1>', self._seek_press, add='+')
        self.seek.bind('<ButtonRelease-1>', self._seek_release, add='+')
        self.dur_lbl = self.lbl(row, '00:00', muted=True, width=56)
        self.dur_lbl.grid(row=0, column=11, padx=(2, 12))
        self.btn(row, 'Prev part', lambda: self.step_part(-1), height=30).grid(
            row=0, column=12, padx=(0, 4))
        self.btn(row, 'Next part', lambda: self.step_part(1), height=30).grid(row=0, column=13)

    def _build_status(self):
        bar = ctk.CTkFrame(self, fg_color=C('surface2'), corner_radius=0)
        bar.grid(row=3, column=0, sticky='ew')
        bar.columnconfigure(0, weight=1)
        ctk.CTkLabel(bar, textvariable=self.status, text_color=C('fg'), font=self.f_ui,
                     anchor='w').grid(row=0, column=0, sticky='w', padx=20, pady=6)
        self.undo_btn = self.btn(bar, 'Undo delete', self.undo_delete, 'a', height=24, width=100)
        self.undo_btn.grid(row=0, column=1, padx=10)
        self.undo_btn.grid_remove()
        self.batch_bar = ctk.CTkProgressBar(bar, width=150, height=10, progress_color=C('accent'),
                                            fg_color=C('border'))
        self.batch_bar.grid(row=0, column=2, padx=(0, 10))
        self.batch_bar.grid_remove()
        self.queue_lbl = self.lbl(bar, muted=True)
        self.queue_lbl.grid(row=0, column=3, sticky='e')
        self.cancel_all_btn = self.btn(bar, 'Cancel all', self.cancel_all, 'a', height=24, width=80)
        self.cancel_all_btn.grid(row=0, column=4, padx=(12, 20))
        self.cancel_all_btn.grid_remove()

    # ---------- theming ----------
    def _restyle(self):
        P = self.P = PALETTE['dark' if self.dark else 'light']
        ctk.set_appearance_mode('dark' if self.dark else 'light')
        s = ttk.Style(self)
        s.theme_use('clam')
        s.layout('Treeview', [('Treeview.treearea', {'sticky': 'nswe'})])
        s.configure('Treeview', background=P['surface'], fieldbackground=P['surface'],
                    foreground=P['fg'], rowheight=28, borderwidth=0, font=('Segoe UI', 10))
        s.configure('Treeview.Heading', background=P['surface2'], foreground=P['muted'],
                    relief='flat', font=('Segoe UI', 9), padding=(8, 5))
        s.map('Treeview', background=[('selected', P['select'])],
              foreground=[('selected', P['fg'])])
        s.map('Treeview.Heading', background=[('active', P['border'])])
        for tag, key in (('idle', 'fg'), ('queued', 'muted'), ('generating', 'accent_text'),
                         ('done', 'ok'), ('error', 'err')):
            self.tree.tag_configure(tag, foreground=P[key])
        self.tb.configure(insertbackground=P['accent_text'], selectbackground=P['select'],
                          selectforeground=P['fg'], background=P['text_bg'], foreground=P['fg'])
        self.tb.tag_configure('reading', background=P['hl'], foreground=P['fg'])
        self.tb.tag_raise('sel')
        for m in self.menus:
            m.configure(bg=P['surface'], fg=P['fg'], activebackground=P['accent'],
                        activeforeground=P['accent_fg'], bd=0, selectcolor=P['accent_text'])
        self.theme_btn.configure(text='Light mode' if self.dark else 'Dark mode')
        self.hub.paint_label()

    def _toggle_theme(self):
        self.dark = not self.dark
        self._restyle()
        self._save_cfg()

    # ---------- voice controls ----------
    def fill_voices(self, ids, labels, prefer):
        cur = self.voice_id() if self.voice_ids else prefer
        self.voice_ids, self.voice_labels = list(ids), list(labels)
        self.voice_menu.configure(values=self.voice_labels or [''])
        idx = ids.index(cur) if cur in ids else (ids.index(prefer) if prefer in ids else 0)
        if labels:
            self.voice_var.set(labels[idx])

    def voice_id(self):
        lab = self.voice_var.get()
        if lab in self.voice_labels:
            return self.voice_ids[self.voice_labels.index(lab)]
        return self.cfg.get('voice', EngineHub.default_voice)

    def _on_speed(self, v):
        self.speed_val = round(round(float(v) / 0.05) * 0.05, 2)
        self.speed_lbl.configure(text=f'{self.speed_val:.2f}x')

    def _on_pitch(self, v):
        self.pitch_st = round(float(v) * 2) / 2
        self.pitch_lbl.configure(text=f'{self.pitch_st:+.1f} st' if self.pitch_st else 'normal')

    def _on_range(self, v):
        self.prange = round(round(float(v) / 0.05) * 0.05, 2)
        self.range_lbl.configure(text=f'{self.prange:.2f}x')

    def _on_volume(self, v):
        self.volume.set(float(v))
        self.player.set_volume(float(v))

    def _reset_voice(self):
        self.pitch_sl.set(0.0)
        self.range_sl.set(1.0)
        self._on_pitch(0.0)
        self._on_range(1.0)

    def _on_pack(self, label):
        keys = list(tv.PACKS)
        key = keys[list(tv.PACKS.values()).index(label)]
        hub = self.hub
        if key == hub.pack:
            return
        if self.pending or hub.loading:
            messagebox.showinfo('Busy', 'Wait for the queue / loading to finish first.')
            self.pack_var.set(tv.PACKS[hub.pack])
            return
        self._save_cfg()
        hub.pack = key
        hub.engine = hub.engines.get(key)
        self._save_cfg()
        hub.start()

    def _reload(self):
        if self.pending:
            messagebox.showinfo('Busy', 'Wait for the queue to finish first.')
            return
        self._save_cfg()
        self.hub.start()

    def _run_benchmark(self):
        hub = self.hub
        if hub.engine is None or hub.loading or self.pending:
            messagebox.showinfo('Busy', 'Engine must be loaded and idle to benchmark.')
            return
        self.bench_btn.configure(state='disabled')
        self.reload_btn.configure(state='disabled')

        def work():
            try:
                rows = hub.engine.benchmark(voice=self.voice_id())
                body = tv.TinyVocaEngine.format_bench(rows)
                self.ui(lambda: self._show_text('Benchmark', body, mono=True))
                self.set_status('Benchmark done.')
            except Exception as e:
                err = str(e)
                self.ui(lambda: messagebox.showerror('Benchmark error', err[-1200:]))
            finally:
                self.ui(lambda: (self.bench_btn.configure(state='normal'),
                                 self.reload_btn.configure(state='normal')))
        threading.Thread(target=work, daemon=True).start()

    def _show_text(self, title, body, mono=False):
        top, frame = self._dialog(title, 640)
        t = ctk.CTkTextbox(frame, width=600, height=min(420, 40 + 20 * (body.count('\n') + 1)),
                           font=ctk.CTkFont(family='Consolas' if mono else 'Segoe UI', size=13),
                           fg_color=C('text_bg'), text_color=C('fg'))
        t.insert('1.0', body)
        t.configure(state='disabled')
        t.pack()
        self.btn(frame, 'Close', top.destroy).pack(pady=(12, 0))

    # ---------- parts ----------
    def _new_part(self, text='', select=True, index=None):
        p = tv.Part(text)
        if index is None:
            self.parts.append(p)
        else:
            self.parts.insert(index, p)
        self.tree.insert('', 'end' if index is None else index, iid=p.uid,
                         values=('', '', '', ''), tags=('idle',))
        self._renumber()
        self._refresh_row(p)
        if select:
            self.select_part(p)
        return p

    def _blank_selected(self):
        self._sync()
        p = self.sel
        if p in self.parts and not p.text.strip() and not p.audio and p.state == 'idle':
            return p
        return None

    def add_part(self):
        if self._blank_selected():
            self.tb.focus_set()
            self.set_status('This part is already empty. Type or paste into it.')
            return
        self._sync()
        i = self.parts.index(self.sel) + 1 if self.sel in self.parts else None
        self._new_part('', index=i)
        self.tb.focus_set()
        self._save_session_soon()

    def _target_parts(self):
        uids = set(self.tree.selection())
        parts = [p for p in self.parts if p.uid in uids]
        if parts:
            return parts
        return [self.sel] if self.sel in self.parts else []

    def select_all_parts(self):
        self.tree.selection_set(tuple(p.uid for p in self.parts))

    def _tree_menu(self, event):
        row = self.tree.identify_row(event.y)
        if row and row not in self.tree.selection():
            self.tree.selection_set(row)
            self._on_tree_select()
        try:
            self.part_ctx.tk_popup(event.x_root, event.y_root)
        finally:
            self.part_ctx.grab_release()

    def step_edit(self, d):
        if self.sel in self.parts:
            j = self.parts.index(self.sel) + d
            if 0 <= j < len(self.parts):
                self.select_part(self.parts[j])

    def _offset(self, index):
        r = self.tb.count('1.0', index, 'chars')
        if not r:
            return 0
        return int(r[0] if isinstance(r, (tuple, list)) else r)

    def _popup_main(self):
        self._refresh_menus()
        b = self.menu_btn
        self.main_menu.tk_popup(b.winfo_rootx() - 150, b.winfo_rooty() + b.winfo_height())

    def _popup_more(self):
        self._refresh_menus()
        b, mm = self.more_btn, self.more_menu
        mm.update_idletasks()
        h = mm.winfo_reqheight() or 24 * (mm.index('end') + 1)
        mm.tk_popup(b.winfo_rootx(), max(0, b.winfo_rooty() - h - 6))

    def _refresh_menus(self):
        st = 'normal' if self._trash else 'disabled'
        for m in (self.more_menu, self.main_menu):
            try:
                m.entryconfigure('Undo last delete', state=st)
            except tk.TclError:
                pass

    # ---------- delete / undo ----------
    def _unload_player(self):
        self.player.unload()
        self.player_part = None
        self._clear_reading()
        self.now_lbl.configure(text='Nothing loaded')
        self.time_lbl.configure(text='00:00')
        self.dur_lbl.configure(text='00:00')
        self.seek.set(0)

    def _unlink_audio(self, path):
        path = Path(path)
        if self.player.path == str(path):
            self._unload_player()
        try:
            path.unlink(missing_ok=True)
            return True
        except OSError:
            return False

    def _drop_parts(self, parts):
        parts = [p for p in self.parts if p in parts]
        if not parts:
            return
        sel_idx = self.parts.index(self.sel) if self.sel in self.parts else 0
        sel_removed = self.sel in parts
        for p in parts:
            if p.state in ('queued', 'generating'):
                self.cancel_part(p)
            if self.player_part is p:
                self._unload_player()
            self.parts.remove(p)
            if self.tree.exists(p.uid):
                self.tree.delete(p.uid)
        if not self.parts:
            self.sel = None
            self._new_part('')
        elif sel_removed:
            self.sel = None
            self.select_part(self.parts[min(sel_idx, len(self.parts) - 1)])
        self._renumber()
        self._update_part_label()
        self._save_session_soon()

    def _remove_parts(self, parts, delete_audio=False):
        parts = [p for p in self.parts if p in parts]
        if not parts:
            return 0, 0
        self._sync()
        snap, failed = [], 0
        for p in parts:
            keep = bool(p.audio)
            if delete_audio and p.audio:
                if p.state not in ('queued', 'generating') and self._unlink_audio(p.audio):
                    keep = False
                else:
                    failed += 1
            snap.append((self.parts.index(p), p.text, str(p.audio) if keep else '',
                         p.number, p.duration))
        self._drop_parts(parts)
        if any(t.strip() or a for _, t, a, _, _ in snap):
            self._trash = snap
        self._offer_undo()
        return len(parts), failed

    def _offer_undo(self):
        if self._trash_after:
            self.after_cancel(self._trash_after)
            self._trash_after = None
        if self._trash:
            self.undo_btn.grid()
            self._trash_after = self.after(180000, self._expire_undo)
        else:
            self.undo_btn.grid_remove()

    def _expire_undo(self):
        self._trash_after = None
        self._trash = []
        self.undo_btn.grid_remove()

    def undo_delete(self):
        if not self._trash:
            self.set_status('Nothing to undo.')
            return
        snap, self._trash = self._trash, []
        self._offer_undo()
        self._sync()
        if len(self.parts) == 1 and not self.parts[0].text.strip() and not self.parts[0].audio:
            ph = self.parts[0]
            self.parts.remove(ph)
            self.tree.delete(ph.uid)
            if self.sel is ph:
                self.sel = None
        first = None
        for idx, text, audio, number, duration in sorted(snap, key=lambda r: r[0]):
            p = self._new_part(text, select=False, index=min(idx, len(self.parts)))
            p.number = number
            if audio and Path(audio).exists():
                p.audio, p.state, p.duration = Path(audio), 'done', float(duration or 0)
            self._refresh_row(p)
            first = first or p
        if first:
            self.select_part(first)
        self._renumber()
        self._save_session_soon()
        self.set_status(f'Restored {len(snap)} part{"s" if len(snap) != 1 else ""}.')

    def _audio_count(self, parts):
        return sum(1 for p in parts if p.audio and Path(p.audio).exists())

    def _report_delete(self, removed, failed, with_audio):
        msg = f'Deleted {removed} part{"s" if removed != 1 else ""}'
        msg += ' and their audio.' if with_audio and not failed else '.'
        if failed:
            msg += f' {failed} audio file(s) could not be deleted (open in another app?).'
        if self._trash:
            msg += '  Undo is in the status bar.'
        self.set_status(msg)

    def _confirm_delete(self, heading, detail, n_audio=0):
        top, body = self._dialog('Confirm delete', 460)
        self.lbl(body, heading, bold=True, wraplength=420, justify='left').pack(anchor='w')
        self.lbl(body, detail, muted=True, wraplength=420, justify='left').pack(anchor='w',
                                                                                  pady=(6, 0))
        audio = tk.BooleanVar(value=False)
        if n_audio:
            self.check(body, f'Also delete the {n_audio} audio file{"s" if n_audio != 1 else ""} '
                             'from disk', audio).pack(anchor='w', pady=(12, 0))
        res = {'ok': False}

        def ok():
            res['ok'] = True
            top.destroy()
        row = ctk.CTkFrame(body, fg_color='transparent')
        row.pack(fill='x', pady=(16, 0))
        self.btn(row, 'Delete', ok, 'a', width=90).pack(side='right')
        self.btn(row, 'Cancel', top.destroy, width=90).pack(side='right', padx=8)
        top.bind('<Escape>', lambda e: top.destroy())
        top.after(150, top.grab_set)
        self.wait_window(top)
        return res['ok'], bool(audio.get()) and res['ok']

    def _delete_with_confirm(self, parts, heading, detail):
        if not parts:
            return
        ok, with_audio = self._confirm_delete(heading, detail, self._audio_count(parts))
        if ok:
            self._report_delete(*self._remove_parts(parts, with_audio), with_audio)

    def delete_selected(self):
        parts = self._target_parts()
        if not parts:
            return
        if not any(p.text.strip() or p.audio for p in parts):
            self._remove_parts(parts)
            return
        n = len(parts)
        self._delete_with_confirm(
            parts, 'Delete this part?' if n == 1 else f'Delete {n} parts?',
            'The text leaves the list. Audio files stay in the output folder unless you tick '
            'the box. Undo brings the parts back right after.')

    def delete_all_parts(self):
        self._sync()
        parts = list(self.parts)
        if not any(p.text.strip() or p.audio for p in parts):
            self.set_status('Nothing to delete.')
            return
        self._delete_with_confirm(parts, f'Delete all {len(parts)} parts?',
                                  'Clears the whole list and cancels anything queued. Audio files '
                                  'stay on disk unless you tick the box.')

    def delete_everything(self):
        self._sync()
        parts = list(self.parts)
        if not any(p.text.strip() or p.audio for p in parts):
            self.set_status('Nothing to delete.')
            return
        n = self._audio_count(parts)
        ok, _ = self._confirm_delete(
            f'Delete ALL {len(parts)} parts and {n} audio file{"s" if n != 1 else ""}?',
            'Every part leaves the list and every audio file is deleted from disk. Undo brings '
            'back the text only.')
        if ok:
            self._report_delete(*self._remove_parts(parts, True), True)

    def delete_finished(self):
        parts = [p for p in self.parts if p.state == 'done']
        if not parts:
            self.set_status('No finished parts to delete.')
            return
        self._delete_with_confirm(parts, f'Delete {len(parts)} finished parts?',
                                  'Only parts that already have audio.')

    def delete_empty(self):
        parts = [p for p in self.parts if not p.text.strip() and not p.audio
                 and p.state not in ('queued', 'generating')]
        if not parts:
            self.set_status('No empty parts.')
            return
        self._remove_parts(parts)
        self.set_status(f'Removed {len(parts)} empty part(s).')

    def delete_selected_audio(self):
        parts = [p for p in self._target_parts() if p.audio and p.state not in ('queued', 'generating')]
        if not parts:
            self.set_status('The selected parts have no audio.')
            return
        if not messagebox.askyesno('Delete audio', f'Delete the audio of {len(parts)} part(s) from '
                                   'disk?\nThe text stays.', parent=self):
            return
        failed = 0
        for p in parts:
            if self._unlink_audio(p.audio):
                p.audio, p.state, p.duration = None, 'idle', 0.0
                p.map, p.starts, p.map_text = [], [], None
            else:
                failed += 1
            self._refresh_row(p)
        self._update_progress_ui()
        self._update_counts()
        self._save_session_soon()
        self.set_status(f'Deleted audio of {len(parts) - failed} part(s).'
                        + (f' {failed} could not be deleted.' if failed else ''))

    # ---------- part tools ----------
    def duplicate_part(self):
        self._sync()
        targets = self._target_parts()
        if not targets:
            return
        last = max(self.parts.index(p) for p in targets)
        first = None
        for k, p in enumerate(targets):
            c = self._new_part(p.text, select=False, index=last + 1 + k)
            first = first or c
        self.select_part(first)
        self._save_session_soon()
        self.set_status(f'Duplicated {len(targets)} part(s).')

    def merge_parts(self):
        self._sync()
        targets = self._target_parts()
        if len(targets) == 1:
            i = self.parts.index(targets[0])
            if i + 1 >= len(self.parts):
                self.set_status('Select two or more parts, or a part that has one after it.')
                return
            targets = [targets[0], self.parts[i + 1]]
        if len(targets) < 2:
            return
        if any(p.state in ('queued', 'generating') for p in targets):
            self.set_status('Wait for the queue to finish before merging.')
            return
        if not messagebox.askyesno('Merge parts', f'Join {len(targets)} parts into one?\nThe merged '
                                   'part needs generating again.', parent=self):
            return
        first = targets[0]
        text = '\n\n'.join(p.text.strip() for p in targets if p.text.strip())
        if self.player_part is first:
            self._unload_player()
        self._drop_parts(targets[1:])
        first.audio, first.state, first.duration = None, 'idle', 0.0
        first.map, first.starts, first.map_text = [], [], None
        if first is self.sel:
            self._set_editor_text(text)
        else:
            first.text = text
        self._refresh_row(first)
        self.select_part(first)
        self._update_counts()
        self._save_session_soon()
        self.set_status(f'Merged {len(targets)} parts.')

    def split_at_cursor(self):
        if not self.sel:
            return
        if self.sel.state in ('queued', 'generating'):
            self.set_status('Wait for this part to finish before splitting it.')
            return
        txt = self.tb.get('1.0', 'end-1c')
        off = self._offset('insert')
        before, after = txt[:off].rstrip(), txt[off:].lstrip()
        if not before or not after:
            self.set_status('Click where the new part should begin, then split.')
            return
        self._set_editor_text(before)
        self._new_part(after, select=False, index=self.parts.index(self.sel) + 1)
        self.set_status('Split into two parts at the cursor.')

    def move_parts(self, d):
        targets = self._target_parts()
        if not targets:
            return
        idxs = sorted(self.parts.index(p) for p in targets)
        stuck = set()
        for i in (idxs if d < 0 else idxs[::-1]):
            j = i + d
            if not 0 <= j < len(self.parts) or j in stuck:
                stuck.add(i)
                continue
            self.parts[i], self.parts[j] = self.parts[j], self.parts[i]
            self.tree.move(self.parts[j].uid, '', j)
        self._renumber()
        self._update_part_label()
        self.tree.see(targets[0].uid)
        self._save_session_soon()

    def generate_targets(self):
        self._sync()
        n = sum(1 for p in self._target_parts() if self.generate_part(p, quiet=True))
        self.set_status(f'Queued {n} part(s).')

    def generate_missing(self):
        self._sync()
        n = 0
        for p in list(self.parts):
            has = bool(p.audio and Path(p.audio).exists())
            if p.text.strip() and not has and p.state not in ('queued', 'generating'):
                n += bool(self.generate_part(p, quiet=True))
        self.set_status(f'Queued {n} part(s) without audio.')

    def retry_failed(self):
        n = sum(1 for p in list(self.parts) if p.state == 'error' and self.generate_part(p, quiet=True))
        self.set_status(f'Queued {n} failed part(s) again.' if n else 'No failed parts.')

    def reveal_selected_audio(self):
        p = next((p for p in self._target_parts() if p.audio and Path(p.audio).exists()), None)
        if p:
            tv.reveal_in_folder(p.audio)
        else:
            self.set_status('No audio file to show yet.')

    def merge_all_audio(self):
        files = [Path(p.audio) for p in self.parts
                 if p.audio and Path(p.audio).exists() and p.state != 'generating']
        if not files:
            self.set_status('No generated audio to merge.')
            return
        if not self.ffmpeg:
            messagebox.showinfo('Merge audio', 'Merging needs ffmpeg.exe next to the script or on PATH.')
            return
        if self._merging:
            return
        out = filedialog.asksaveasfilename(
            parent=self, title='Save merged audio', initialdir=str(self.out_dir),
            initialfile=f'audiobook.{datetime.now():%Y-%m-%d}.mp3', defaultextension='.mp3',
            filetypes=[('MP3', '*.mp3'), ('WAV', '*.wav')])
        if not out:
            return
        self._merging = True
        self.set_status(f'Merging {len(files)} files ...')

        def work():
            lst = None
            try:
                fd, lst = tempfile.mkstemp(suffix='.txt')
                with os.fdopen(fd, 'w', encoding='utf-8') as f:
                    for p in files:
                        f.write("file '" + p.resolve().as_posix().replace("'", "'\\''") + "'\n")
                codec = (['-codec:a', 'pcm_s16le'] if out.lower().endswith('.wav')
                         else ['-codec:a', 'libmp3lame', '-qscale:a', '4'])
                r = subprocess.run([self.ffmpeg, '-y', '-loglevel', 'error', '-f', 'concat', '-safe',
                                    '0', '-i', lst, '-vn'] + codec + [out],
                                   capture_output=True, text=True, creationflags=NO_WINDOW)
                if r.returncode != 0:
                    raise RuntimeError((r.stderr or 'ffmpeg failed').strip()[-600:])
                self.set_status(f'Merged {len(files)} files into {Path(out).name}')
            except Exception as e:
                err = str(e)
                self.ui(lambda: messagebox.showerror('Merge audio', err[-900:]))
                self.set_status('Merge failed.')
            finally:
                if lst:
                    try:
                        os.unlink(lst)
                    except OSError:
                        pass
                self._merging = False
        threading.Thread(target=work, daemon=True).start()

    # ---------- text files / zoom ----------
    def save_part_txt(self):
        self._sync()
        if not self.sel or not self.sel.text.strip():
            self.set_status('This part is empty.')
            return
        path = filedialog.asksaveasfilename(parent=self, defaultextension='.txt',
                                            initialfile=f'{tv.start_slug(self.sel.text)}.txt',
                                            filetypes=[('Text', '*.txt')])
        if path:
            Path(path).write_text(self.sel.text, encoding='utf-8')
            self.set_status(f'Saved {Path(path).name}')

    def save_all_txt(self):
        self._sync()
        texts = [p.text.strip() for p in self.parts if p.text.strip()]
        if not texts:
            self.set_status('Nothing to save.')
            return
        path = filedialog.asksaveasfilename(parent=self, defaultextension='.txt',
                                            initialfile='all_parts.txt', filetypes=[('Text', '*.txt')])
        if path:
            Path(path).write_text('\n\n'.join(texts), encoding='utf-8')
            self.set_status(f'Saved {len(texts)} parts to {Path(path).name}')

    def zoom_text(self, d):
        size = 14 if d == 0 else max(9, min(34, self.f_text_size + d))
        self.f_text_size = size
        self.f_text.configure(size=size)
        self._save_cfg()
        self.set_status(f'Text size {size}.')

    def _renumber(self):
        for i, p in enumerate(self.parts):
            self.tree.set(p.uid, 'n', str(i + 1))
        self._update_counts()

    def _update_counts(self):
        n = len(self.parts)
        done = sum(1 for p in self.parts if p.state == 'done')
        self.count_lbl.configure(text=f'{done}/{n} generated')
        if self.pending:
            total = max(1, self._batch_total)
            self.queue_lbl.configure(text=f'{self._batch_done}/{total} done')
            self.batch_bar.set(self._batch_done / total)
            self.batch_bar.grid()
            self.cancel_all_btn.grid()
        else:
            self.cancel_all_btn.grid_remove()
            self.queue_lbl.configure(text='')
            self.batch_bar.grid_remove()
            self._batch_total = self._batch_done = 0
        self._totals_soon()

    def _totals_soon(self):
        if self._tot_after:
            self.after_cancel(self._tot_after)
        self._tot_after = self.after(350, self._update_totals)

    def _update_totals(self):
        self._tot_after = None
        words = sum(len(p.text.split()) for p in self.parts)
        made = sum(p.duration for p in self.parts if p.state == 'done')
        self.total_lbl.configure(text=f'{words:,} words  \u00b7  about {tv.fmt_time(words / 160 * 60)}'
                                      f'  \u00b7  {tv.fmt_time(made)} generated')

    def _refresh_row(self, p):
        if not self.tree.exists(p.uid):
            return
        name = re.sub(r'\s+', ' ', p.text.strip())[:40] or '(empty)'
        st = {'idle': '', 'queued': 'queued', 'error': 'failed',
              'generating': f'{int(p.progress * 100)}%',
              'done': f'done  {tv.fmt_time(p.duration)}' if p.duration else 'done'}[p.state]
        words = len(p.text.split())
        self.tree.set(p.uid, 'name', name)
        self.tree.set(p.uid, 'words', f'{words:,}' if words else '')
        self.tree.set(p.uid, 'status', st)
        self.tree.item(p.uid, tags=(p.state,))

    def _on_tree_select(self, e=None):
        sel = self.tree.selection()
        if not sel:
            return
        if len(sel) > 1:
            self.set_status(f'{len(sel)} parts selected. Right-click the list for actions.')
            return
        part = next((p for p in self.parts if p.uid == sel[0]), None)
        if part and part is not self.sel:
            self.select_part(part)

    def select_part(self, part):
        if part is self.sel:
            return
        self._sync()
        self.sel = part
        self.tb.delete('1.0', 'end')
        self.tb.insert('1.0', part.text)
        self.tb.edit_reset()
        self.tb.edit_modified(False)
        self._hl_idx = None
        self._clear_reading()
        if self.tree.exists(part.uid) and self.tree.selection() != (part.uid,):
            self.tree.selection_set(part.uid)
            self.tree.see(part.uid)
        self._update_stats()
        self._update_part_label()
        self._update_progress_ui()

    def _update_part_label(self):
        if self.sel in self.parts:
            self.part_lbl.configure(text=f'Part {self.parts.index(self.sel) + 1} of {len(self.parts)}')

    # ---------- editor text ----------
    def _sync(self):
        if self.sel is not None:
            self.sel.text = self.tb.get('1.0', 'end-1c')

    def _on_modified(self, e=None):
        if self.tb.edit_modified():
            self.tb.edit_modified(False)
            self._sync()
            if self.sel:
                self._refresh_row(self.sel)
            self._update_stats()
            self._save_session_soon()

    def _set_editor_text(self, txt):
        self.tb.edit_separator()
        self.tb.delete('1.0', 'end')
        self.tb.insert('1.0', txt)
        self.tb.edit_separator()
        self._sync()
        if self.sel:
            self._refresh_row(self.sel)
        self._update_stats()
        self._save_session_soon()

    def _update_stats(self):
        t = self.tb.get('1.0', 'end-1c').strip()
        words = len(re.findall(r'\S+', t))
        self.stats_lbl.configure(text=f'{len(t):,} chars   {words:,} words   about '
                                      f'{tv.fmt_time(tv.estimate_seconds(t))} of audio')
        self._totals_soon()

    def _clip(self):
        try:
            return self.clipboard_get()
        except tk.TclError:
            self.set_status('Clipboard is empty.')
            return ''

    def _clean_clip(self, force=False):
        raw = self._clip()
        if not raw:
            return ''
        if not (force or self.auto_clean.get()):
            return raw
        rep = {}
        txt = tv.clean_text(raw, self.clean_opts, finish=True, report=rep,
                            repl=self.cfg.get('replacements', ''))
        self.set_status(tv.report_text(rep))
        return txt

    def _on_paste(self, event=None):
        if self.run_mode.get() == 'auto':
            self.auto_paste()
        else:
            self.paste_cursor()
        return 'break'

    def _select_all(self, event=None):
        self.tb.tag_add('sel', '1.0', 'end-1c')
        return 'break'

    def _context_menu(self, event):
        self.tb.focus_set()
        self.ctx.tk_popup(event.x_root, event.y_root)

    # ---------- manual / automatic ----------
    def _paint_run_mode(self):
        auto = self.run_mode.get() == 'auto'
        on = dict(fg_color=C('accent'), hover_color=C('accent_hover'), text_color=C('accent_fg'))
        off = dict(fg_color=C('surface2'), hover_color=C('border'), text_color=C('muted'))
        self.manual_btn.configure(**(off if auto else on))
        self.auto_btn.configure(**(on if auto else off))

    def _set_run_mode(self, mode):
        self.run_mode.set(mode)
        self._paint_run_mode()
        self._save_cfg()
        self.set_status('AUTOMATIC: paste = clean + split if long + generate.' if mode == 'auto'
                        else 'MANUAL: you drive. Paste, clean and generate yourself.')

    def auto_paste(self):
        txt = self._clean_clip(force=True)
        if not txt:
            return
        self._sync()
        limit = max(50, int(self.cfg.get('split_words', 1200)))
        pieces = (tv.split_parts(txt, limit, bool(self.cfg.get('split_chapters', True)))
                  if len(txt.split()) > limit else [txt])
        if not pieces:
            return
        created = []
        if self._blank_selected():
            cur = self.sel
            self._set_editor_text(pieces[0])
            created.append(cur)
            rest, at = pieces[1:], self.parts.index(cur) + 1
        else:
            rest = pieces
            at = self.parts.index(self.sel) + 1 if self.sel in self.parts else len(self.parts)
        for k, t in enumerate(rest):
            created.append(self._new_part(t, select=not created, index=at + k))
        self._renumber()
        queued = sum(1 for p in created if self.generate_part(p, quiet=True))
        self.set_status(f'Auto: cleaned and queued {queued} part(s).')
        self._save_session_soon()

    def paste_cursor(self):
        txt = self._clean_clip()
        if not txt:
            return
        self.tb.edit_separator()
        try:
            self.tb.delete('sel.first', 'sel.last')
        except tk.TclError:
            pass
        self.tb.insert('insert', txt)
        self.tb.edit_separator()
        self.tb.see('insert')
        self._sync()
        if self.sel:
            self._refresh_row(self.sel)
        self._update_stats()
        self._save_session_soon()

    def paste_replace(self):
        txt = self._clean_clip()
        if txt:
            self._set_editor_text(txt)

    def paste_new_part(self):
        txt = self._clean_clip()
        if not txt:
            return
        if self._blank_selected():
            self._set_editor_text(txt)
        else:
            i = self.parts.index(self.sel) + 1 if self.sel in self.parts else None
            self._new_part(txt, index=i)
        self._save_session_soon()

    def paste_split(self):
        txt = self._clean_clip()
        if txt:
            self._open_split(txt, False)

    def load_txt(self):
        txt = self._read_txt()
        if txt:
            self._set_editor_text(txt)

    def load_txt_split(self):
        txt = self._read_txt()
        if txt:
            self._open_split(txt, False)

    def _read_txt(self):
        path = filedialog.askopenfilename(parent=self, filetypes=[('Text', '*.txt *.md'), ('All', '*.*')])
        if not path:
            return ''
        raw = None
        for enc in ('utf-8-sig', 'utf-16', 'cp1252'):
            try:
                raw = Path(path).read_text(encoding=enc)
                break
            except Exception:
                continue
        if raw is None:
            messagebox.showerror('Open file', 'Could not read that file.')
            return ''
        rep = {}
        txt = tv.clean_text(raw, self.clean_opts, finish=False, report=rep,
                            repl=self.cfg.get('replacements', ''))
        self.set_status(f'Loaded {Path(path).name}. ' + tv.report_text(rep))
        return txt

    def clean_box(self):
        raw = self.tb.get('1.0', 'end-1c')
        if not raw.strip():
            return
        rep = {}
        txt = tv.clean_text(raw, self.clean_opts, report=rep, repl=self.cfg.get('replacements', ''))
        self._set_editor_text(txt)
        self.set_status(tv.report_text(rep) + '  (Ctrl+Z undoes it)')

    def _clear(self):
        self._set_editor_text('')
        self.tb.focus_set()

    # ---------- dialogs ----------
    def _dialog(self, title, width=560):
        top = ctk.CTkToplevel(self)
        top.title(title)
        top.configure(fg_color=C('bg'))
        top.transient(self)
        top.resizable(False, False)
        body = ctk.CTkFrame(top, fg_color='transparent')
        body.pack(fill='both', expand=True, padx=18, pady=18)
        self.update_idletasks()
        x = self.winfo_rootx() + max(20, (self.winfo_width() - width) // 2)
        top.geometry(f'+{x}+{self.winfo_rooty() + 90}')
        top.after(200, top.lift)
        return top, body

    def open_clean_options(self):
        top, body = self._dialog('Cleaning options')
        self.lbl(body, 'Emoji, symbols and pictographs are always removed.', muted=True).pack(
            anchor='w', pady=(0, 10))
        vars_, cur = {}, self.clean_opts
        for key, label in tv.CLEAN_LABELS:
            v = tk.BooleanVar(value=cur.get(key, True))
            vars_[key] = v
            self.check(body, label, v).pack(anchor='w', pady=3)

        def save():
            self.cfg['clean'] = {k: v.get() for k, v in vars_.items()}
            self._save_cfg()
            top.destroy()
        row = ctk.CTkFrame(body, fg_color='transparent')
        row.pack(fill='x', pady=(14, 0))
        self.btn(row, 'Reset', lambda: [v.set(tv.CLEAN_DEFAULTS[k]) for k, v in vars_.items()],
                 width=80).pack(side='left')
        self.btn(row, 'Save', save, 'a', width=80).pack(side='right')
        self.btn(row, 'Cancel', top.destroy, width=80).pack(side='right', padx=8)

    def open_replacements(self):
        top, body = self._dialog('Pronunciation / replacements', 520)
        self.lbl(body, 'One per line:  word => how it should be said\n'
                       'Examples:   Nairobi => Nye-robi      GPU => G P U      Mt. => Mount\n'
                       'Whole words, any capitalisation. Applied every time text is cleaned.',
                 muted=True, justify='left').pack(anchor='w', pady=(0, 8))
        t = ctk.CTkTextbox(body, width=520, height=220, font=ctk.CTkFont(family='Consolas', size=13),
                           fg_color=C('text_bg'), text_color=C('fg'), border_width=1,
                           border_color=C('border'))
        t.pack()
        t.insert('1.0', self.cfg.get('replacements', ''))

        def save():
            self.cfg['replacements'] = t.get('1.0', 'end-1c')
            self._save_cfg()
            top.destroy()
        row = ctk.CTkFrame(body, fg_color='transparent')
        row.pack(fill='x', pady=(12, 0))
        self.btn(row, 'Save', save, 'a', width=80).pack(side='right')
        self.btn(row, 'Cancel', top.destroy, width=80).pack(side='right', padx=8)

    def split_current(self):
        txt = self.tb.get('1.0', 'end-1c').strip()
        if not txt:
            self.set_status('Nothing to split.')
            return
        self._open_split(tv.clean_text(txt, self.clean_opts, finish=False,
                                       repl=self.cfg.get('replacements', '')), True)

    def _open_split(self, text, replace_current):
        top, body = self._dialog('Split into parts', 520)
        total = len(text.split())
        self.lbl(body, f'{total:,} words  (about {tv.fmt_time(tv.estimate_seconds(text))} of audio)',
                 bold=True).pack(anchor='w')
        row = ctk.CTkFrame(body, fg_color='transparent')
        row.pack(fill='x', pady=(12, 4))
        self.lbl(row, 'Words per part').pack(side='left')
        words = tk.StringVar(value=str(int(self.cfg.get('split_words', 1200))))
        ctk.CTkEntry(row, textvariable=words, width=80, fg_color=C('surface2'), text_color=C('fg'),
                     border_color=C('border')).pack(side='left', padx=10)
        chapters = tk.BooleanVar(value=bool(self.cfg.get('split_chapters', True)))
        self.check(body, 'Start a new part at "Chapter / Part / Prologue ..." headings',
                   chapters).pack(anchor='w', pady=4)
        gen_now = tk.BooleanVar(value=False)
        self.check(body, 'Generate all parts right away', gen_now).pack(anchor='w', pady=4)
        info = self.lbl(body, muted=True)
        info.pack(anchor='w', pady=(8, 0))

        def wval():
            try:
                return max(50, int(words.get()))
            except ValueError:
                return 1200

        def preview(*_):
            n = len(tv.split_parts(text, wval(), chapters.get()))
            info.configure(text=f'Will make {n} part{"s" if n != 1 else ""}.')
        words.trace_add('write', preview)
        chapters.trace_add('write', preview)
        preview()

        def go():
            w = wval()
            pieces = tv.split_parts(text, w, chapters.get())
            self.cfg['split_words'], self.cfg['split_chapters'] = w, chapters.get()
            top.destroy()
            self._apply_split(pieces, replace_current, gen_now.get())
        r2 = ctk.CTkFrame(body, fg_color='transparent')
        r2.pack(fill='x', pady=(14, 0))
        self.btn(r2, 'Split', go, 'a', width=80).pack(side='right')
        self.btn(r2, 'Cancel', top.destroy, width=80).pack(side='right', padx=8)

    def _apply_split(self, pieces, replace_current, gen_now):
        if not pieces:
            return
        self._sync()
        cur, created = self.sel, []
        if cur is not None and (replace_current or not cur.text.strip()):
            self._set_editor_text(pieces[0])
            created.append(cur)
            rest, at = pieces[1:], self.parts.index(cur) + 1
        else:
            rest = pieces
            at = self.parts.index(cur) + 1 if cur in self.parts else len(self.parts)
        for k, txt in enumerate(rest):
            created.append(self._new_part(txt, select=False, index=at + k))
        self._renumber()
        self.set_status(f'Split into {len(pieces)} parts.')
        self._save_session_soon()
        if gen_now:
            for p in created:
                self.generate_part(p)

    def _show_shortcuts(self):
        messagebox.showinfo('Keyboard shortcuts', (
            'Ctrl+Enter           Generate this part\n'
            'Ctrl+Shift+Enter     Generate all parts\n'
            'Ctrl+V               Paste clean at cursor\n'
            'Ctrl+Shift+V         Replace everything with clipboard\n'
            'Ctrl+N               Paste clipboard as a new part\n'
            'Ctrl+Space           Play / pause\n'
            'Alt+Left / Right     Back / forward 5 seconds\n'
            'Alt+Shift+Left/Right Back / forward 10 seconds\n'
            'Ctrl+click in text   Jump playback to that sentence\n'
            'Ctrl + / - / 0       Bigger / smaller / reset text (or Ctrl+wheel)\n'
            'Alt+Up / Down        Move the selected parts\n'
            'Alt+PageUp / Down    Open previous / next part\n'
            'Parts list:          Ctrl+A select all, Del delete, right-click for more'))

    def _bind_keys(self):
        b = lambda seq, fn: self.bind_all(seq, lambda e: (fn(), 'break')[1])
        b('<Control-Return>', self.generate_selected)
        b('<Control-Shift-Return>', self.generate_all)
        b('<Control-Shift-V>', self.paste_replace)
        b('<Control-Shift-v>', self.paste_replace)
        b('<Control-n>', self.paste_new_part)
        b('<Control-space>', self.toggle_play)
        b('<Alt-Left>', lambda: self.skip(-5))
        b('<Alt-Right>', lambda: self.skip(5))
        b('<Alt-Shift-Left>', lambda: self.skip(-10))
        b('<Alt-Shift-Right>', lambda: self.skip(10))
        b('<Control-equal>', lambda: self.zoom_text(1))
        b('<Control-plus>', lambda: self.zoom_text(1))
        b('<Control-minus>', lambda: self.zoom_text(-1))
        b('<Control-0>', lambda: self.zoom_text(0))
        b('<Alt-Up>', lambda: self.move_parts(-1))
        b('<Alt-Down>', lambda: self.move_parts(1))
        b('<Alt-Prior>', lambda: self.step_edit(-1))
        b('<Alt-Next>', lambda: self.step_edit(1))

    # ---------- session ----------
    def _save_session_soon(self):
        if self._save_after:
            self.after_cancel(self._save_after)
        self._save_after = self.after(1500, self._save_session)

    def _save_session(self):
        self._save_after = None
        if not self.remember.get():
            return
        try:
            data = {'parts': [{'text': p.text, 'audio': str(p.audio) if p.audio else '',
                               'number': p.number, 'duration': p.duration} for p in self.parts],
                    'selected': self.parts.index(self.sel) if self.sel in self.parts else 0}
            SESSION_FILE.write_text(json.dumps(data), encoding='utf-8')
        except Exception:
            pass

    def _load_session(self):
        data = {}
        if self.remember.get():
            try:
                data = json.loads(SESSION_FILE.read_text(encoding='utf-8'))
            except Exception:
                data = {}
        for d in data.get('parts', []):
            p = self._new_part(d.get('text', ''), select=False)
            p.number = d.get('number')
            a = d.get('audio')
            if a and Path(a).exists():
                p.audio, p.state, p.duration = Path(a), 'done', float(d.get('duration') or 0)
            self._refresh_row(p)
        if not self.parts:
            self._new_part('', select=False)
        self.select_part(self.parts[min(int(data.get('selected', 0)), len(self.parts) - 1)])
        self._on_speed(self.speed_val)
        self._on_pitch(self.pitch_st)
        self._on_range(self.prange)
        self._update_counts()

    def _forget_session(self):
        try:
            SESSION_FILE.unlink(missing_ok=True)
        except Exception:
            pass
        self.set_status('Saved parts forgotten (audio files are untouched).')

    # ---------- generate ----------
    def _prepare(self, text):
        return tv.clean_text(text, self.clean_opts, repl=self.cfg.get('replacements', ''))

    def generate_selected(self):
        if self.sel:
            self.generate_part(self.sel)

    def generate_all(self):
        self._sync()
        n = 0
        for p in list(self.parts):
            if p.text.strip() and p.state not in ('queued', 'generating'):
                n += bool(self.generate_part(p, quiet=True))
        self.set_status(f'Queued {n} part(s).')

    def generate_part(self, part, quiet=False):
        if part is self.sel:
            self._sync()
        if part.state in ('queued', 'generating'):
            return False
        text = self._prepare(part.text)
        if not text:
            if not quiet:
                self.set_status('Nothing to generate. Paste some text first.')
            return False
        part.text = text
        if part is self.sel:
            self._set_editor_text(text)
        job = tv.Job(part, text, self.voice_id(), round(self.speed_val, 2),
                     bool(self.mp3.get() and self.ffmpeg))
        part.job, part.state, part.progress, part.error = job, 'queued', 0.0, ''
        if self.pending == 0:
            self._batch_total = self._batch_done = 0
        self._batch_total += 1
        self.pending += 1
        self.jobs_q.put(job)
        self._refresh_row(part)
        self._update_progress_ui()
        self._update_counts()
        self._save_cfg()
        if not quiet:
            self.set_status('Queued.')
        return True

    def cancel_part(self, part):
        if part.job and part.state in ('queued', 'generating'):
            part.job.cancel.set()
            if part.state == 'queued':
                part.state = 'idle'
                self._refresh_row(part)
                self._update_progress_ui()

    def cancel_selected(self):
        if self.sel:
            self.cancel_part(self.sel)

    def cancel_all(self):
        if self.pending > 1 and not messagebox.askyesno(
                'Cancel all', f'Cancel {self.pending} queued/running jobs?', parent=self):
            return
        for p in self.parts:
            self.cancel_part(p)
        self.set_status('Cancelled the queue.')

    def _update_progress_ui(self):
        p = self.sel
        if not p:
            return
        if p.state == 'generating':
            self.pbar.set(p.progress)
            self.prog_lbl.configure(text=f'{int(p.progress * 100)}%   {p.eta}')
        elif p.state == 'queued':
            self.pbar.set(0)
            self.prog_lbl.configure(text='Waiting in queue ...')
        elif p.state == 'done':
            self.pbar.set(1)
            self.prog_lbl.configure(text=f'Done  {tv.fmt_time(p.duration)} of audio')
        elif p.state == 'error':
            self.pbar.set(0)
            self.prog_lbl.configure(text='Failed. ' + (p.error.splitlines() or [''])[0][:40])
        else:
            self.pbar.set(0)
            self.prog_lbl.configure(text='')
        self._update_part_label()

    # ---------- worker ----------
    def _worker(self):
        while True:
            job = self.jobs_q.get()
            part = job.part
            try:
                if job.cancel.is_set():
                    continue
                self._run_job(job)
            except tv.Cancelled:
                part.state = 'idle'
                self.set_status('Cancelled.')
            except Exception as e:
                part.state, part.error = 'error', str(e) or repr(e)
                self.set_status('Generation failed (double-click the part for details).')
            finally:
                def fin(part=part):
                    self.pending = max(0, self.pending - 1)
                    self._batch_done += 1
                    self._refresh_row(part)
                    if part is self.sel:
                        self._update_progress_ui()
                    self._update_counts()
                self.ui(fin)

    def _pick_number(self, part):
        n = part.number
        if n:
            pref = f'{n:03d}.'
            try:
                clash = any(p.name.startswith(pref) and p != part.audio for p in self.out_dir.iterdir())
            except OSError:
                clash = False
            if not clash:
                return n
        return tv.next_number(self.out_dir)

    def _run_job(self, job):
        part, hub = job.part, self.hub
        if not hub.ready.is_set():
            self.set_status('Waiting for the engine ...')
            while not hub.ready.wait(0.4):
                if job.cancel.is_set():
                    raise tv.Cancelled()
        part.state, part.progress, part.eta = 'generating', 0.0, ''
        self.ui(lambda: (self._refresh_row(part), self._update_progress_ui()))
        t0 = time.time()
        chunks = tv.chunk_text(job.text, hub.max_chars)
        if not chunks:
            raise RuntimeError('No speakable text found.')
        total = sum(len(c.text) for c in chunks)
        pcm, mp, t, sr, done = [], [], 0.0, None, 0
        for i, c in enumerate(chunks):
            if job.cancel.is_set():
                raise tv.Cancelled()
            if not re.search(r'\w', c.text):
                done += len(c.text)
                continue
            self.set_status(f'Generating part ... sentence {i + 1} of {len(chunks)}')
            data, sr_i = hub.synth(c.text, job.voice, job.speed)
            sr = sr or sr_i
            dur = len(data) / 2 / sr
            last = i == len(chunks) - 1
            gap = 0.35 if last else (hub.gap_para if c.para_end else hub.gap_sentence)
            pcm += [data, b'\x00\x00' * int(sr * gap)]
            mp.append((t, t + dur + gap, c.a, c.b))
            t += dur + gap
            done += len(c.text)
            frac = done / total
            eta = (time.time() - t0) * (1 - frac) / frac if frac > 0 else 0
            part.progress = frac
            part.eta = f'about {tv.fmt_time(eta)} left' if frac < 1 else ''
            self.ui(lambda p=part: (self._refresh_row(p),
                                    self._update_progress_ui() if p is self.sel else None))
        if job.cancel.is_set():
            raise tv.Cancelled()
        if sr is None:
            raise RuntimeError('No speakable text found.')
        audio = b''.join(pcm)
        self.out_dir.mkdir(parents=True, exist_ok=True)
        num = self._pick_number(part)
        stem = f'{num:03d}.{hub.short(job.voice)}.{datetime.now():%Y-%m-%d}.{job.slug}'
        wav = self.out_dir / f'{stem}.wav'
        tv.write_wav(wav, audio, sr)
        final, note = wav, ''
        if job.mp3:
            self.set_status('Encoding MP3 ...')
            mp3 = wav.with_suffix('.mp3')
            try:
                subprocess.run([self.ffmpeg, '-y', '-loglevel', 'error', '-i', str(wav), '-codec:a',
                                'libmp3lame', '-qscale:a', '4', str(mp3)], check=True,
                               creationflags=NO_WINDOW)
                wav.unlink(missing_ok=True)
                final = mp3
            except Exception:
                note = ' (MP3 failed, kept WAV)'
        old = part.audio
        if (self.replace_old.get() and old and Path(old).exists() and Path(old) != final
                and Path(old).parent == self.out_dir):
            try:
                Path(old).unlink()
            except OSError:
                pass
        part.audio, part.number, part.duration = final, num, len(audio) / 2 / sr
        part.map, part.map_text = mp, job.text
        part.starts = [m[0] for m in mp]
        part.state, part.progress = 'done', 1.0
        self.set_status(f'Saved {final.name}{note}')
        self.ui(lambda: (hub.paint_label(), self._save_session_soon()))

    # ---------- player ----------
    def _play_part(self, part, start=0.0, autoplay=True):
        if not part.audio or not Path(part.audio).exists():
            self.set_status('This part has no audio yet. Generate it first.')
            return
        path = str(part.audio)
        if self.player.path == path and self.player.loaded:
            self._after_load(part, None, None, start, autoplay)
            return
        self._loading_audio = True
        self.set_status('Loading audio ...')

        def work():
            try:
                pcm, sr = tv.load_pcm_file(path, self.ffmpeg)
                self.ui(lambda: self._after_load(part, pcm, sr, start, autoplay))
            except Exception as e:
                err = str(e)
                self._loading_audio = False
                self.ui(lambda: messagebox.showerror('Audio', err[-800:]))
        threading.Thread(target=work, daemon=True).start()

    def _after_load(self, part, pcm, sr, start, autoplay):
        self._loading_audio = False
        try:
            if pcm is not None:
                self.player.load(pcm, sr, part.audio)
            self.player_part = part
            self._hl_idx = None
            n = self.parts.index(part) + 1 if part in self.parts else '?'
            self.now_lbl.configure(text=f'Part {n}   {Path(part.audio).name}')
            self.dur_lbl.configure(text=tv.fmt_time(self.player.duration))
            self.seek.configure(to=max(1.0, self.player.duration))
            if autoplay:
                self.player.play(start)
            else:
                self.player.seek(start)
            self.set_status('Playing.' if autoplay else 'Loaded. Press Play.')
        except Exception as e:
            messagebox.showerror('Audio', f'Could not start playback.\n\n{e}\n\nIs pygame installed?')

    def listen_selected(self):
        if not self.sel:
            return
        if self.sel.state == 'error':
            messagebox.showerror('Generation failed', self.sel.error[-1500:])
        else:
            self._play_part(self.sel)

    def toggle_play(self):
        if self.player.loaded:
            self.player.toggle()
        elif self.sel:
            self._play_part(self.sel)

    def stop_play(self):
        self.player.stop()
        self._clear_reading()

    def skip(self, delta):
        if self.player.loaded:
            self.player.skip(delta)
        elif self.sel and self.sel.audio:
            self._play_part(self.sel, autoplay=False)

    def step_part(self, d):
        if not self.parts:
            return
        cur = self.player_part if self.player_part in self.parts else self.sel
        j = self.parts.index(cur) + d
        while 0 <= j < len(self.parts):
            if self.parts[j].audio:
                self.select_part(self.parts[j])
                self._play_part(self.parts[j])
                return
            j += d
        self.set_status('No more generated parts that way.')

    def _seek_cmd(self, v):
        if self._dragging:
            self.time_lbl.configure(text=tv.fmt_time(float(v)))

    def _seek_press(self, event):
        self._dragging = True

    def _seek_release(self, event):
        self._dragging = False
        if self.player.loaded:
            self.player.seek(float(self.seek.get()))

    def _ctrl_click(self, event):
        part = self.sel
        if not part or not part.map_valid:
            return None
        off = self._offset(self.tb.index(f'@{event.x},{event.y}'))
        k = 0
        for n, (t0, t1, a, b) in enumerate(part.map):
            if a <= off:
                k = n
        t = part.map[k][0]
        if self.player_part is part and self.player.loaded:
            self.player.seek(t)
            if self.player.state != 'playing':
                self.player.play(t)
        else:
            self._play_part(part, start=t)
        return 'break'

    def _clear_reading(self):
        self.tb.tag_remove('reading', '1.0', 'end')
        self._hl_idx = None

    def _tick(self):
        pl = self.player
        try:
            if pl.loaded:
                pos = pl.position()
                if not self._dragging:
                    self.seek.set(min(pos, max(1.0, pl.duration)))
                    self.time_lbl.configure(text=tv.fmt_time(pos))
                self.play_btn.configure(text='Pause' if pl.state == 'playing' else 'Play')
                if pl.poll_ended():
                    self._on_play_end()
                self._update_reading(pos)
            else:
                self.play_btn.configure(text='Play')
        finally:
            self.after(200, self._tick)

    def _update_reading(self, pos):
        part = self.player_part
        if (not self.follow.get() or part is None or part is not self.sel
                or self.player.state == 'stopped' or not part.map_valid):
            if self._hl_idx is not None:
                self._clear_reading()
            return
        k = max(0, bisect.bisect_right(part.starts, pos) - 1)
        if k != self._hl_idx:
            self._hl_idx = k
            a, b = part.map[k][2], part.map[k][3]
            self.tb.tag_remove('reading', '1.0', 'end')
            self.tb.tag_add('reading', f'1.0+{a}c', f'1.0+{b}c')
            self.tb.see(f'1.0+{a}c')

    def _on_play_end(self):
        self.seek.set(0)
        self.time_lbl.configure(text='00:00')
        self._clear_reading()
        if self.autonext.get() and self.player_part in self.parts:
            i = self.parts.index(self.player_part)
            for p in self.parts[i + 1:]:
                if p.audio:
                    self.select_part(p)
                    self._play_part(p)
                    return
        self.set_status('Finished.')

    # ---------- thread-safe helpers ----------
    def ui(self, fn):
        self.ui_q.put(fn)

    def set_status(self, msg):
        self.ui(lambda: self.status.set(msg))

    def _pump(self):
        try:
            while True:
                self.ui_q.get_nowait()()
        except queue.Empty:
            pass
        except Exception:
            traceback.print_exc()
        self.after(80, self._pump)

    # ---------- misc ----------
    def _open_output(self):
        self.out_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(self.out_dir)
        except AttributeError:
            subprocess.Popen(['xdg-open', str(self.out_dir)])

    def _change_output(self):
        d = filedialog.askdirectory(parent=self, title='Output folder', initialdir=str(self.out_dir))
        if d:
            self.out_dir = Path(d)
            self._save_cfg()
            self.set_status(f'Output folder: {d}')


def main():
    missing, pip_names = tv.Backend.deps_missing()
    if missing:
        py = ROOT / '.venv' / 'Scripts' / 'python.exe'
        _fatal('Missing Python packages: ' + ', '.join(missing) + '\n\nInstall with:\n\n'
               f'"{py if py.exists() else "python"}" -m pip install {pip_names}\n\nthen launch again.')
        sys.exit(1)
    Studio().mainloop()


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)
    except Exception:
        _fatal(traceback.format_exc())
        sys.exit(1)
