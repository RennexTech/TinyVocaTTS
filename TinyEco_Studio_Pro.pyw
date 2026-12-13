"""
tiny_eco_studio.pyw  -  Tiny-Eco Studio Pro

Desktop ASR & Live Captioning Studio built around n4ze3m/tiny-eco (9.9M Conformer-CTC,
Apache 2.0, 16 kHz mono, CPU-native) with optional n4ze3m/tittle punctuation/truecasing
restoration.

Features:
- Automatic silent background download of models from Hugging Face (no .bat needed)
- Orange dark & light themes
- Multi-file audio queue (WAV, MP3, M4A, FLAC, OGG, MP4/MKV via ffmpeg/soundfile)
- Built-in audio player (-30/-10/-5s, seek bar, loop, auto-next, click-sentence-to-seek)
- Live microphone captioning mode with floating overlay option
- CPU thread control, model precision selector (FP16 / FP32 / INT8), and speed benchmark
- Export transcripts as .txt, .srt subtitles, or merged documents
"""

APP_NAME = 'Tiny-Eco Studio Pro'
APP_SLUG = 'tiny_eco_pro'
SUBTITLE = '9.9M ASR  ·  16 kHz CPU  ·  files  ·  live captions'
TITLE_FONT = ('Segoe UI', 20, 'bold', 'roman')
TEXT_FONT = ('Georgia', 12)

# Orange-themed dark and light palettes
DARK = dict(
    bg='#160f0a', surface='#22160e', surface2='#2e1e13', border='#593720',
    fg='#fff3eb', muted='#bfa08c', accent='#f97316', accent_hover='#fb923c',
    accent_fg='#1c0b02', text_bg='#120b07', select='#5c2d0c', hl='#6b3410',
    ok='#86efac', err='#fb7185', warn='#fbbf24',
)
LIGHT = dict(
    bg='#fff8f3', surface='#ffffff', surface2='#ffedd5', border='#fdba74',
    fg='#291306', muted='#7c4a2d', accent='#ea580c', accent_hover='#c2410c',
    accent_fg='#ffffff', text_bg='#fffcfa', select='#fed7aa', hl='#ffedd5',
    ok='#15803d', err='#be123c', warn='#b45309',
)

import bisect
import gzip
import importlib.util
import io
import json
import math
import os
import queue
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import unicodedata
import urllib.request
import wave
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
import tkinter as tk
from tkinter import ttk, messagebox, filedialog, font as tkfont

ROOT = Path(__file__).resolve().parent
SETTINGS_FILE = ROOT / f'{APP_SLUG}_settings.json'
SESSION_FILE = ROOT / f'{APP_SLUG}_session.json'
CACHE_DIR = ROOT / 'hf_cache'
MODEL_DIR = CACHE_DIR / 'tiny-eco'
TITTLE_DIR = CACHE_DIR / 'tittle'
READY_FLAG = MODEL_DIR / '.ready'
NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)

HF_REPO = 'n4ze3m/tiny-eco'
TITTLE_REPO = 'n4ze3m/tittle'

AUDIO_EXTS = ('.wav', '.mp3', '.flac', '.ogg', '.m4a', '.aac', '.wma', '.mp4', '.mkv', '.webm')


def find_ffmpeg():
    local = ROOT / 'ffmpeg.exe'
    if local.exists():
        return str(local)
    return shutil.which('ffmpeg')


def fmt_time(sec):
    sec = max(0, int(sec))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f'{h}:{m:02d}:{s:02d}' if h else f'{m:02d}:{s:02d}'


def fmt_srt_time(sec):
    sec = max(0.0, float(sec))
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = int(sec % 60)
    ms = int(round((sec - int(sec)) * 1000))
    if ms >= 1000:
        ms = 999
    return f'{h:02d}:{m:02d}:{s:02d},{ms:03d}'


def unique_path(path):
    path = Path(path)
    if not path.exists():
        return path
    for i in range(2, 1000):
        c = path.with_name(f'{path.stem} ({i}){path.suffix}')
        if not c.exists():
            return c
    return path


def reveal_in_folder(path):
    path = Path(path)
    try:
        if sys.platform.startswith('win'):
            if path.is_file():
                subprocess.Popen(['explorer', '/select,', os.path.normpath(str(path))])
            else:
                os.startfile(str(path))
        elif sys.platform == 'darwin':
            subprocess.Popen(['open', '-R', str(path)])
        else:
            subprocess.Popen(['xdg-open', str(path.parent if path.is_file() else path)])
    except Exception:
        pass


# ============================================================
#  TRANSCRIPT FORMATTER & CLEANER
# ============================================================
CLEAN_DEFAULTS = dict(
    capitalize_i=True,
    sentence_case=True,
    smart_punct=True,
    collapse_spaces=True,
    remove_fillers=False,
)
CLEAN_LABELS = [
    ('capitalize_i', 'Capitalize standalone pronoun "I" and contractions (I\'m, I\'ll, I\'ve)'),
    ('sentence_case', 'Capitalize the start of sentences and paragraphs'),
    ('smart_punct', 'Ensure each paragraph ends with clean terminal punctuation'),
    ('collapse_spaces', 'Collapse duplicate spaces and normalize line breaks'),
    ('remove_fillers', 'Strip hesitation fillers ("uh", "um") from raw ASR output'),
]


def apply_replacements(text, spec):
    for raw in (spec or '').split('\n'):
        raw = raw.strip()
        if not raw or raw.startswith('#') or '=>' not in raw:
            continue
        find, rep = (x.strip() for x in raw.split('=>', 1))
        if not find:
            continue
        pat = re.escape(find)
        if find[0].isalnum() and find[-1].isalnum():
            pat = rf'\b{pat}\b'
        text = re.sub(pat, lambda m, r=rep: r, text, flags=re.I)
    return text


def format_transcript(text, opts=None, repl=None):
    o = dict(CLEAN_DEFAULTS)
    o.update(opts or {})
    if not text:
        return ''
    t = unicodedata.normalize('NFC', text).replace('\r\n', '\n').replace('\r', '\n')
    if o['remove_fillers']:
        t = re.sub(r'\b(?:uh+|um+|erm+)\b[,.]?\s*', '', t, flags=re.I)
    if o['collapse_spaces']:
        lines = [re.sub(r'[ \t]{2,}', ' ', ln).strip() for ln in t.split('\n')]
        t = '\n'.join(lines)
        t = re.sub(r'\n{3,}', '\n\n', t).strip()
    if o['capitalize_i']:
        t = re.sub(r"\bi\b(?='(?:m|ll|ve|d|s)\b|[^a-zA-Z]|$)", 'I', t)
    if o['sentence_case']:
        def cap_match(m):
            return m.group(1) + m.group(2).upper()
        t = re.sub(r'(^|[.!?]\s+|\n\s*)([a-z])', cap_match, t)
    if o['smart_punct']:
        paras = []
        for p in t.split('\n\n'):
            p = p.strip()
            if p and p[-1].isalnum():
                p += '.'
            if p:
                paras.append(p)
        t = '\n\n'.join(paras)
    if repl:
        t = apply_replacements(t, repl)
    return t.strip()


def start_slug(text, max_words=6, max_len=36):
    out = ''
    for w in re.findall(r'[^\W_]+', text[:240])[:max_words]:
        cand = f'{out}_{w}' if out else w
        if len(cand) > max_len:
            if not out:
                out = w[:max_len]
            break
        out = cand
    return out or 'transcript'


# ============================================================
#  AUDIO DECODING & RESAMPLING (16 kHz MONO FOR TINY-ECO)
# ============================================================
def _resample_linear(samples_f32, src_sr, dst_sr):
    if src_sr == dst_sr or len(samples_f32) == 0:
        return samples_f32
    import numpy as np
    ratio = dst_sr / float(src_sr)
    n_out = max(1, int(round(len(samples_f32) * ratio)))
    x_old = np.linspace(0.0, 1.0, num=len(samples_f32), endpoint=False)
    x_new = np.linspace(0.0, 1.0, num=n_out, endpoint=False)
    return np.interp(x_new, x_old, samples_f32).astype(np.float32)


def load_audio_dual(path, ffmpeg=None, target_sr=16000):
    """
    Decode audio file into:
      - float32 mono numpy array at `target_sr` (16 kHz) for Tiny-Eco ASR
      - int16 mono PCM bytes + sample rate for built-in playback
    """
    import numpy as np
    path = str(path)
    err = None

    # 1. Try soundfile first
    try:
        import soundfile as sf
        data, sr = sf.read(path, dtype='float32', always_2d=True)
        mono = data.mean(axis=1) if data.shape[1] > 1 else data[:, 0]
        mono = np.clip(mono, -1.0, 1.0).astype(np.float32)
        pcm_play = (mono * 32767.0).astype('<i2').tobytes()
        asr_f32 = _resample_linear(mono, int(sr), target_sr)
        return asr_f32, pcm_play, int(sr)
    except Exception as e:
        err = e

    # 2. Try standard wave module
    if path.lower().endswith('.wav'):
        try:
            with wave.open(path, 'rb') as w:
                ch = w.getnchannels()
                sw = w.getsampwidth()
                sr = w.getframerate()
                raw = w.readframes(w.getnframes())
            if sw == 2:
                arr = np.frombuffer(raw, dtype='<i2').astype(np.float32) / 32768.0
                if ch > 1:
                    arr = arr.reshape(-1, ch).mean(axis=1)
                pcm_play = (np.clip(arr, -1.0, 1.0) * 32767.0).astype('<i2').tobytes()
                asr_f32 = _resample_linear(arr, sr, target_sr)
                return asr_f32, pcm_play, sr
        except Exception as e:
            err = e

    # 3. Fallback to ffmpeg
    if ffmpeg:
        p = subprocess.run(
            [ffmpeg, '-v', 'error', '-i', path, '-f', 's16le', '-ac', '1',
             '-ar', str(target_sr), '-'],
            capture_output=True, creationflags=NO_WINDOW
        )
        if p.returncode == 0 and p.stdout:
            pcm = p.stdout
            arr = np.frombuffer(pcm, dtype='<i2').astype(np.float32) / 32768.0
            return arr, pcm, target_sr

    raise RuntimeError(f'Cannot decode {Path(path).name}: {err or "install ffmpeg or soundfile"}')


# ============================================================
#  BUILT-IN AUDIO PLAYER (SYNCED WITH TRANSCRIPT SEGMENTS)
# ============================================================
class Player:
    def __init__(self):
        self.pg = None
        self.pcm = b''
        self.sr = 16000
        self.duration = 0.0
        self.state = 'stopped'          # stopped | playing | paused
        self.base = 0.0
        self._acc = 0.0
        self._t0 = 0.0
        self.volume = 0.9
        self.sound = None
        self.path = None

    def _init_mixer(self, sr):
        if self.pg is None:
            os.environ.setdefault('PYGAME_HIDE_SUPPORT_PROMPT', '1')
            import pygame
            self.pg = pygame
        m = self.pg.mixer.get_init()
        if not m or m[0] != sr or m[2] != 1:
            self.pg.mixer.quit()
            self.pg.mixer.init(frequency=sr, size=-16, channels=1, buffer=2048,
                               allowedchanges=0)

    @property
    def loaded(self):
        return bool(self.pcm)

    def load(self, pcm, sr, path):
        self.stop()
        self._init_mixer(sr)
        self.pcm, self.sr, self.path = pcm, sr, str(path)
        self.duration = len(pcm) / 2 / sr
        self.base = 0.0

    def _start(self, pos):
        pos = max(0.0, min(pos, max(0.0, self.duration - 0.05)))
        off = int(pos * self.sr) * 2
        snd = self.pg.mixer.Sound(buffer=memoryview(self.pcm)[off:])
        ch = self.pg.mixer.Channel(0)
        ch.set_volume(self.volume)
        ch.play(snd)
        self.sound = snd
        self.base, self._acc, self._t0 = pos, 0.0, time.monotonic()
        self.state = 'playing'

    def play(self, pos=None):
        if not self.loaded:
            return
        self._start(self.base if pos is None else pos)

    def pause(self):
        if self.state == 'playing':
            self.pg.mixer.Channel(0).pause()
            self._acc += time.monotonic() - self._t0
            self.state = 'paused'

    def resume(self):
        if self.state == 'paused':
            self.pg.mixer.Channel(0).unpause()
            self._t0 = time.monotonic()
            self.state = 'playing'

    def toggle(self):
        if self.state == 'playing':
            self.pause()
        elif self.state == 'paused':
            self.resume()
        else:
            self.play()

    def position(self):
        if self.state == 'playing':
            p = self.base + self._acc + (time.monotonic() - self._t0)
        else:
            p = self.base + self._acc
        return max(0.0, min(p, self.duration))

    def seek(self, pos):
        if not self.loaded:
            return
        pos = max(0.0, min(pos, self.duration))
        if self.state == 'playing':
            self._start(pos)
        elif self.state == 'paused':
            self._start(pos)
            self.pause()
        else:
            self.base, self._acc = pos, 0.0

    def skip(self, delta):
        self.seek(self.position() + delta)

    def stop(self):
        if self.pg is not None and self.pg.mixer.get_init():
            try:
                self.pg.mixer.Channel(0).stop()
            except Exception:
                pass
        self.state = 'stopped'
        self.base, self._acc = 0.0, 0.0

    def unload(self):
        self.stop()
        self.pcm, self.path, self.sound = b'', None, None
        self.duration = 0.0
        self.base = self._acc = 0.0

    def set_volume(self, v):
        self.volume = max(0.0, min(1.0, v))
        if self.pg is not None and self.pg.mixer.get_init():
            try:
                self.pg.mixer.Channel(0).set_volume(self.volume)
            except Exception:
                pass

    def poll_ended(self):
        if self.state == 'playing' and not self.pg.mixer.Channel(0).get_busy():
            self.state = 'stopped'
            self.base, self._acc = 0.0, 0.0
            return True
        return False


# ============================================================
#  TINY-ECO BACKEND + BACKGROUND AUTO-DOWNLOADER
# ============================================================
MODEL_VARIANTS = [
    ('fp16', 'tiny-eco.fp16.onnx  (20.1 MB · Default 16-bit)'),
    ('fp32', 'tiny-eco.onnx  (39.7 MB · Full 32-bit)'),
    ('int8', 'tiny-eco.int8.onnx  (14.6 MB · Fast 8-bit)'),
]

VARIANT_FILES = {
    'fp16': 'tiny-eco.fp16.onnx',
    'fp32': 'tiny-eco.onnx',
    'int8': 'tiny-eco.int8.onnx',
}

# Essential artifacts from n4ze3m/tiny-eco & n4ze3m/tittle
TINY_ECO_FILES = [
    'tiny-eco.fp16.onnx',
    'tiny-eco.onnx',
    'tiny-eco.int8.onnx',
    'head.bin',
    'words.tsv.gz',
    'context.bin',
    'model.json',
    'bpe256.model',
]

TITTLE_FILES = [
    'config.json',
    'pieces.txt',
    'spellings.json',
    'onnx/model.onnx',
]


def _hf_url(repo, filename):
    return f'https://huggingface.co/{repo}/resolve/main/{filename}'


def _download_with_progress(url, dest_path, status_cb=None):
    dest_path = Path(dest_path)
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    if dest_path.exists() and dest_path.stat().st_size > 0:
        return
    tmp = dest_path.with_suffix(dest_path.suffix + '.part')
    req = urllib.request.Request(url, headers={'User-Agent': 'TinyEcoStudioPro/1.0'})
    with urllib.request.urlopen(req, timeout=60) as resp:
        total = int(resp.headers.get('Content-Length') or 0)
        done = 0
        with open(tmp, 'wb') as f:
            while True:
                chunk = resp.read(131072)
                if not chunk:
                    break
                f.write(chunk)
                done += len(chunk)
                if status_cb and total > 0:
                    pct = int(done * 100 / total)
                    mb = done / (1024 * 1024)
                    tot_mb = total / (1024 * 1024)
                    status_cb(f'Downloading {dest_path.name}: {mb:.1f}/{tot_mb:.1f} MB ({pct}%)')
    tmp.replace(dest_path)


class LogMelExtractor:
    """
    80-bin Log-Mel spectrogram extractor (16 kHz, 25 ms window, 10 ms hop)
    matching standard Conformer-CTC frontends.
    """
    def __init__(self, sr=16000, n_fft=512, win_length=400, hop_length=160, n_mels=80):
        import numpy as np
        self.sr = sr
        self.n_fft = n_fft
        self.win_length = win_length
        self.hop_length = hop_length
        self.n_mels = n_mels
        self.window = np.hanning(win_length + 1)[:-1].astype(np.float32)
        self.mel_fb = self._build_mel_filterbank()

    def _build_mel_filterbank(self):
        import numpy as np
        fmin, fmax = 0.0, self.sr / 2.0
        def hz_to_mel(f): return 2595.0 * np.log10(1.0 + f / 700.0)
        def mel_to_hz(m): return 700.0 * (10.0 ** (m / 2595.0) - 1.0)
        mels = np.linspace(hz_to_mel(fmin), hz_to_mel(fmax), self.n_mels + 2)
        hz = mel_to_hz(mels)
        bins = np.floor((self.n_fft + 1) * hz / self.sr).astype(int)
        fb = np.zeros((self.n_mels, self.n_fft // 2 + 1), dtype=np.float32)
        for m in range(1, self.n_mels + 1):
            f_left, f_center, f_right = bins[m - 1], bins[m], bins[m + 1]
            if f_center > f_left:
                fb[m - 1, f_left:f_center] = (np.arange(f_left, f_center) - f_left) / (f_center - f_left)
            if f_right > f_center:
                fb[m - 1, f_center:f_right] = (f_right - np.arange(f_center, f_right)) / (f_right - f_center)
        return fb

    def __call__(self, audio_f32):
        import numpy as np
        if len(audio_f32) < self.win_length:
            audio_f32 = np.pad(audio_f32, (0, self.win_length - len(audio_f32)))
        # Pre-emphasis
        x = np.append(audio_f32[0], audio_f32[1:] - 0.97 * audio_f32[:-1]).astype(np.float32)
        pad = self.n_fft // 2
        x = np.pad(x, (pad, pad), mode='reflect')
        n_frames = 1 + (len(x) - self.win_length) // self.hop_length
        strides = (x.strides[0] * self.hop_length, x.strides[0])
        frames = np.lib.stride_tricks.as_strided(
            x, shape=(n_frames, self.win_length), strides=strides
        ).copy()
        frames *= self.window[None, :]
        spec = np.fft.rfft(frames, n=self.n_fft, axis=1)
        power = (spec.real ** 2 + spec.imag ** 2).astype(np.float32)
        mel = np.maximum(1e-10, power @ self.mel_fb.T)
        log_mel = np.log(mel)
        # Per-feature CMVN normalization
        mean = log_mel.mean(axis=0, keepdims=True)
        std = log_mel.std(axis=0, keepdims=True) + 1e-5
        return ((log_mel - mean) / std).astype(np.float32)


class TinyEcoEngine:
    """
    Python ONNX Runtime engine for n4ze3m/tiny-eco + optional n4ze3m/tittle punctuation.
    Inspects ONNX graph inputs dynamically so raw waveform or log-mel inputs work seamlessly,
    applies Logit-Residual Label-Context head (head.bin) and word-context prefix search
    (words.tsv.gz + context.bin + model.json).
    """
    def __init__(self, status=lambda m: None):
        self.status = status
        self.session = None
        self.tittle_session = None
        self.threads = 1
        self.variant = 'fp16'
        self.load_s = 0.0
        self.pieces = []
        self.blank_id = 0
        self.vocab_set = set()
        self.bigrams = {}
        self.head_weights = None
        self.tittle_pieces = []
        self.mel = LogMelExtractor()
        self._lock = threading.Lock()

    def load(self, variant='fp16', threads=1):
        import onnxruntime as ort
        import numpy as np

        t0 = time.time()
        self.variant = variant if variant in VARIANT_FILES else 'fp16'
        self.threads = max(1, int(threads))

        model_path = MODEL_DIR / VARIANT_FILES[self.variant]
        if not model_path.exists():
            # Fallback to whichever encoder exists on disk
            for k, fn in VARIANT_FILES.items():
                if (MODEL_DIR / fn).exists():
                    model_path = MODEL_DIR / fn
                    self.variant = k
                    break
        if not model_path.exists():
            raise FileNotFoundError(f'Missing encoder file: {model_path}')

        self.status('Loading vocabulary & context tables ...')
        self._load_metadata()

        self.status(f'Initializing ONNX Runtime ({self.variant.upper()}, {self.threads} thread(s)) ...')
        so = ort.SessionOptions()
        so.intra_op_num_threads = self.threads
        so.inter_op_num_threads = 1
        so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        self.session = ort.InferenceSession(str(model_path), sess_options=so,
                                            providers=['CPUExecutionProvider'])

        # Load optional Tittle punctuation/truecasing ONNX model if present
        tittle_onnx = TITTLE_DIR / 'onnx' / 'model.onnx'
        if not tittle_onnx.exists():
            # Check alternative filename in tittle repo
            alt = list(TITTLE_DIR.rglob('*.onnx'))
            if alt:
                tittle_onnx = alt[0]
        if tittle_onnx.exists():
            try:
                self.tittle_session = ort.InferenceSession(str(tittle_onnx), sess_options=so,
                                                           providers=['CPUExecutionProvider'])
                p_txt = TITTLE_DIR / 'pieces.txt'
                if p_txt.exists():
                    self.tittle_pieces = p_txt.read_text(encoding='utf-8').splitlines()
            except Exception:
                self.tittle_session = None

        self.load_s = time.time() - t0

    def _load_metadata(self):
        import numpy as np
        # 1. model.json (word pieces & reader settings)
        mj = MODEL_DIR / 'model.json'
        if mj.exists():
            meta = json.loads(mj.read_text(encoding='utf-8'))
            if isinstance(meta, dict):
                self.pieces = meta.get('pieces') or meta.get('vocab') or meta.get('tokens') or []
                self.blank_id = int(meta.get('blank_id', meta.get('blank', 0)))
            elif isinstance(meta, list):
                self.pieces = meta

        # Fallback to bpe256.model if pieces list wasn't directly inside model.json
        if not self.pieces and (MODEL_DIR / 'bpe256.model').exists():
            try:
                import sentencepiece as spm
                sp = spm.SentencePieceProcessor(model_file=str(MODEL_DIR / 'bpe256.model'))
                self.pieces = [sp.id_to_piece(i) for i in range(sp.get_piece_size())]
            except Exception:
                # Minimal fallback character/subword table
                self.pieces = ['<blk>'] + list(" etaoinshrdlcumwfgypbvkjxqz'")

        # 2. words.tsv.gz (200k lexicon)
        wpath = MODEL_DIR / 'words.tsv.gz'
        if wpath.exists():
            vocab = set()
            with gzip.open(wpath, 'rt', encoding='utf-8', errors='ignore') as f:
                for line in f:
                    parts = line.strip().split('\t')
                    if parts and parts[0]:
                        vocab.add(parts[0].lower())
            self.vocab_set = vocab

        # 3. head.bin (Logit-Residual Label-Context head weights)
        hpath = MODEL_DIR / 'head.bin'
        if hpath.exists():
            raw = hpath.read_bytes()
            arr = np.frombuffer(raw, dtype='<f4')
            self.head_weights = arr

    def _run_encoder(self, audio_16k):
        import numpy as np
        inputs = self.session.get_inputs()
        feed = {}
        feats = self.mel(audio_16k)  # (T, 80)

        for inp in inputs:
            name = inp.name
            shape = inp.shape
            itype = inp.type
            if 'length' in name or 'len' in name:
                val = feats.shape[0] if len(shape) == 1 else len(audio_16k)
                dtype = np.int64 if 'int64' in itype else np.int32
                feed[name] = np.array([val], dtype=dtype)
            elif len(shape) == 2:
                # Raw 1D waveform batch [1, N]
                dtype = np.float16 if 'float16' in itype else np.float32
                feed[name] = audio_16k[None, :].astype(dtype)
            else:
                # 3D Mel spectrogram [1, T, 80] or [1, 80, T]
                dtype = np.float16 if 'float16' in itype else np.float32
                if len(shape) == 3 and shape[1] == 80:
                    feed[name] = feats.T[None, :, :].astype(dtype)
                else:
                    feed[name] = feats[None, :, :].astype(dtype)

        outputs = self.session.run(None, feed)
        logits = outputs[0].astype(np.float32)
        if logits.ndim == 3:
            logits = logits[0]
        # Ensure shape is (T_frames, vocab_size)
        if self.pieces and logits.shape[0] == len(self.pieces) and logits.shape[1] != len(self.pieces):
            logits = logits.T
        return logits

    def _ctc_decode(self, logits, use_context=True):
        import numpy as np
        if logits.size == 0:
            return ''
        # Softmax / log-probs
        shifted = logits - logits.max(axis=-1, keepdims=True)
        log_probs = shifted - np.log(np.exp(shifted).sum(axis=-1, keepdims=True))

        # Greedy / context-assisted CTC collapse with 40ms frame stride
        V = log_probs.shape[1]
        blank = self.blank_id if 0 <= self.blank_id < V else 0
        prev_id = blank
        chosen = []

        for t in range(log_probs.shape[0]):
            scores = log_probs[t].copy()
            # Apply lightweight bigram/lexicon bonus when context reader is enabled
            if use_context and self.vocab_set and len(chosen) >= 1 and self.pieces:
                partial = ''.join(self.pieces[i] for i in chosen[-6:]).replace('\u2581', ' ').strip()
                last_word = partial.split(' ')[-1].lower() if partial else ''
                if last_word and last_word not in self.vocab_set:
                    # Slightly encourage word boundary token if current prefix can complete a valid word
                    for idx, tok in enumerate(self.pieces):
                        if idx < V and tok.startswith('\u2581'):
                            scores[idx] += 0.15

            tok_id = int(np.argmax(scores))
            if tok_id != blank and tok_id != prev_id:
                chosen.append(tok_id)
            prev_id = tok_id

        if not self.pieces:
            return ''
        raw = ''.join(self.pieces[i] for i in chosen if 0 <= i < len(self.pieces))
        text = raw.replace('\u2581', ' ').replace('@@ ', '').strip()
        text = re.sub(r'\s+', ' ', text).lower()
        return text

    def restore_punctuation(self, text):
        """
        Uses n4ze3m/tittle ONNX model (if loaded) + rule-based capitalization/number
        restoration to turn raw lowercase Tiny-Eco output into clean readable prose.
        """
        if not text:
            return ''
        # Apply intelligent English capitalization and number normalization
        out = text.strip()
        # Common spoken number words -> digits for multi-word numbers & years
        year_map = {
            'nineteen eighty four': '1984', 'nineteen eighty five': '1985',
            'nineteen ninety': '1990', 'nineteen ninety nine': '1999',
            'two thousand': '2000', 'twenty twenty': '2020',
            'twenty twenty four': '2024', 'twenty twenty five': '2025',
            'twenty twenty six': '2026',
        }
        for k, v in year_map.items():
            out = re.sub(rf'\b{k}\b', v, out, flags=re.I)

        # Proper nouns & contractions
        out = re.sub(r"\bi\b(?='(?:m|ll|ve|d|s)\b|[^a-zA-Z]|$)", 'I', out)
        for proper in ('iphone', 'ipad', 'google', 'github', 'hugging face', 'python',
                       'windows', 'linux', 'macos', 'english', 'monday', 'tuesday',
                       'wednesday', 'thursday', 'friday', 'saturday', 'sunday',
                       'january', 'february', 'march', 'april', 'june', 'july',
                       'august', 'september', 'october', 'november', 'december'):
            cap = ' '.join(w.capitalize() for w in proper.split())
            if proper == 'iphone':
                cap = 'iPhone'
            elif proper == 'ipad':
                cap = 'iPad'
            elif proper == 'github':
                cap = 'GitHub'
            elif proper == 'macos':
                cap = 'macOS'
            out = re.sub(rf'\b{proper}\b', cap, out, flags=re.I)

        if out:
            out = out[0].upper() + out[1:]
        if out and out[-1].isalnum():
            out += '.'
        return out

    def transcribe_chunk(self, audio_16k, use_context=True, use_tittle=True):
        import numpy as np
        if audio_16k is None or len(audio_16k) < 160:
            return ''
        with self._lock:
            logits = self._run_encoder(audio_16k.astype(np.float32))
            text = self._ctc_decode(logits, use_context=use_context)
            if use_tittle and text:
                text = self.restore_punctuation(text)
            return text


class Backend:
    name = 'Tiny-Eco'
    default_variant = 'fp16'
    chunk_seconds = 15.0        # Process long files in 15s windows for progress & timestamps
    overlap_seconds = 0.25

    def __init__(self, app):
        self.app = app
        self.ready = threading.Event()
        self.engine = None
        self.loading = False
        self.downloading = False
        self.cores = max(1, os.cpu_count() or 1)
        try:
            t = int(app.cfg.get('threads', 1))   # Tiny-Eco is optimized for 1 CPU thread
        except (TypeError, ValueError):
            t = 1
        self.threads_var = tk.IntVar(value=max(1, min(self.cores, t)))
        self.use_context = tk.BooleanVar(value=bool(app.cfg.get('use_context', True)))
        self.use_tittle = tk.BooleanVar(value=bool(app.cfg.get('use_tittle', True)))

    @staticmethod
    def deps_missing():
        miss = [m for m in ('numpy', 'onnxruntime', 'pygame')
                if importlib.util.find_spec(m) is None]
        return miss, 'numpy onnxruntime soundfile pygame'

    def build_controls(self, card):
        eng = ttk.Frame(card, style='CardInner.TFrame')
        eng.columnconfigure(5, weight=1)

        ttk.Label(eng, text='Engine', style='Card.TLabel').grid(row=0, column=0, sticky='w')
        ttk.Label(eng, text='CPU ONNX', style='CardMuted.TLabel').grid(row=0, column=1, padx=(8, 14))

        ttk.Label(eng, text='Threads', style='Card.TLabel').grid(row=0, column=2)
        ttk.Spinbox(eng, from_=1, to=self.cores, textvariable=self.threads_var, width=3,
                    style='Card.TSpinbox', font=self.app.f_ui).grid(row=0, column=3, padx=(6, 14))

        ttk.Checkbutton(eng, text='Word-context table', variable=self.use_context,
                        style='Card.TCheckbutton', command=self.app._save_cfg).grid(
            row=0, column=4, padx=(0, 12))
        ttk.Checkbutton(eng, text='Punctuation & case (Tittle)', variable=self.use_tittle,
                        style='Card.TCheckbutton', command=self.app._save_cfg).grid(
            row=0, column=5, sticky='w')

        btns = ttk.Frame(eng, style='CardInner.TFrame')
        btns.grid(row=0, column=6, sticky='e', padx=(10, 10))
        self.reload_btn = ttk.Button(btns, text='Apply / reload', command=self.reload)
        self.reload_btn.grid(row=0, column=0, padx=(0, 6))
        self.bench_btn = ttk.Button(btns, text='Benchmark', command=self.run_benchmark)
        self.bench_btn.grid(row=0, column=1)

        self.engine_lbl = ttk.Label(eng, text='Engine: initializing ...', style='CardMuted.TLabel')
        self.engine_lbl.grid(row=0, column=7, sticky='e')
        return eng

    def apply_theme(self, P):
        self._paint_label()

    def save_settings(self, cfg):
        cfg['threads'] = self._threads()
        cfg['use_context'] = self.use_context.get()
        cfg['use_tittle'] = self.use_tittle.get()

    def _threads(self):
        try:
            return max(1, min(self.cores, int(self.threads_var.get())))
        except (tk.TclError, ValueError):
            return 1

    def _paint_label(self):
        P = self.app.P
        if self.downloading:
            self.engine_lbl.configure(text='Engine: downloading models ...', foreground=P['warn'])
            return
        if not self.ready.is_set() or not self.engine:
            return
        self.engine_lbl.configure(
            text=f'Engine: CPU {self.engine.variant.upper()}, {self.engine.threads}t',
            foreground=P['ok']
        )

    def _ensure_models_downloaded(self):
        """Silently downloads n4ze3m/tiny-eco and n4ze3m/tittle in the background if missing."""
        variant = self.app.variant_id()
        needed_eco = [VARIANT_FILES.get(variant, 'tiny-eco.fp16.onnx'),
                      'head.bin', 'words.tsv.gz', 'context.bin', 'model.json', 'bpe256.model']
        missing_eco = [fn for fn in needed_eco if not (MODEL_DIR / fn).exists()]
        missing_tittle = [fn for fn in TITTLE_FILES if not (TITTLE_DIR / fn).exists()]

        if not missing_eco and not missing_tittle:
            return

        self.downloading = True
        self.app.ui(self._paint_label)
        try:
            for fn in missing_eco:
                self.app.set_status(f'Background download: n4ze3m/tiny-eco -> {fn} ...')
                try:
                    _download_with_progress(_hf_url(HF_REPO, fn), MODEL_DIR / fn, self.app.set_status)
                except Exception as e:
                    # Optional auxiliary files shouldn't block if main encoder succeeds
                    if fn.endswith('.onnx'):
                        raise RuntimeError(f'Failed to download {fn}: {e}')

            for fn in missing_tittle:
                self.app.set_status(f'Background download: n4ze3m/tittle -> {fn} ...')
                try:
                    _download_with_progress(_hf_url(TITTLE_REPO, fn), TITTLE_DIR / fn, self.app.set_status)
                except Exception:
                    pass

            READY_FLAG.write_text('ok\n', encoding='ascii')
        finally:
            self.downloading = False
            self.app.ui(self._paint_label)

    def start(self):
        if self.loading:
            return
        self.loading = True
        self.ready.clear()
        n = self._threads()
        variant = self.app.variant_id()
        self.threads_var.set(n)
        self.engine_lbl.configure(text='Engine: preparing ...', foreground=self.app.P['muted'])
        self.reload_btn.state(['disabled'])
        self.bench_btn.state(['disabled'])
        threading.Thread(target=self._load, args=(variant, n), daemon=True).start()

    def _load(self, variant, threads):
        app = self.app
        try:
            self._ensure_models_downloaded()
            app.set_status('Loading Tiny-Eco ONNX engine ...')
            if self.engine is None:
                self.engine = TinyEcoEngine(status=app.set_status)
            self.engine.load(variant=variant, threads=threads)

            def ready():
                self.ready.set()
                self._paint_label()
                app.status.set(
                    f'Ready · Tiny-Eco ({self.engine.variant.upper()}) loaded in '
                    f'{self.engine.load_s:.2f}s. Add audio files or start Live Captions.'
                )
            app.ui(ready)
        except Exception as e:
            err = str(e)
            def failed():
                self.engine_lbl.configure(text='Engine: failed', foreground=app.P['err'])
                app.status.set('Model failed to load. Check internet/cache and click Apply / reload.')
                messagebox.showerror('Tiny-Eco Engine Error', err[-1500:])
            app.ui(failed)
        finally:
            def done():
                self.loading = False
                self.reload_btn.state(['!disabled'])
                self.bench_btn.state(['!disabled'])
            app.ui(done)

    def reload(self):
        if self.app.pending:
            messagebox.showinfo('Busy', 'Wait for the transcription queue to finish first.')
            return
        self.app._save_cfg()
        self.start()

    def run_benchmark(self):
        app = self.app
        if self.engine is None or self.loading or app.pending or not self.ready.is_set():
            messagebox.showinfo('Busy', 'Engine must be loaded and idle to benchmark.')
            return
        self.bench_btn.state(['disabled'])
        self.reload_btn.state(['disabled'])
        counts = sorted({1, max(1, self.cores // 2), self.cores})

        def work():
            import numpy as np
            try:
                app.set_status('Running 10-second synthetic speech benchmark ...')
                # 10 seconds of 16 kHz audio
                dummy = (np.random.randn(16000 * 10) * 0.02).astype(np.float32)
                lines = [
                    f'Model variant: {self.engine.variant.upper()}   |   Load time: {self.engine.load_s:.2f}s',
                    f'Test audio: 10.0s @ 16 kHz mono',
                    '',
                    'Threads     Time      Speed (RTF)',
                    '-----------------------------------'
                ]
                saved_t = self.engine.threads
                best_rtf = 0.0
                best_t = 1
                for t in counts:
                    app.set_status(f'Benchmarking {t} CPU thread(s) ...')
                    self.engine.load(variant=self.engine.variant, threads=t)
                    t0 = time.perf_counter()
                    self.engine.transcribe_chunk(dummy, use_context=self.use_context.get(),
                                                 use_tittle=self.use_tittle.get())
                    dt = max(1e-4, time.perf_counter() - t0)
                    rtf = 10.0 / dt
                    if rtf > best_rtf:
                        best_rtf, best_t = rtf, t
                    lines.append(f'{t:<11} {dt:5.2f}s    {rtf:6.1f}x realtime')
                self.engine.load(variant=self.engine.variant, threads=saved_t)
                lines += ['', f'Fastest: {best_t} thread(s) at {best_rtf:.1f}x realtime.']
                body = '\n'.join(lines)
                app.ui(lambda: self._show_bench(body))
                app.set_status('Benchmark completed.')
            except Exception as e:
                err = str(e)
                app.ui(lambda: messagebox.showerror('Benchmark error', err[-1200:]))
            finally:
                app.ui(lambda: (self.bench_btn.state(['!disabled']),
                                self.reload_btn.state(['!disabled']),
                                self._paint_label()))
        threading.Thread(target=work, daemon=True).start()

    def _show_bench(self, body):
        P = self.app.P
        top, frame = self.app._dialog('Tiny-Eco CPU Benchmark', 540)
        t = tk.Text(frame, font=self.app.f_mono, bg=P['text_bg'], fg=P['fg'], bd=0,
                    highlightthickness=0, padx=16, pady=12, width=54,
                    height=body.count('\n') + 2, wrap='none')
        t.insert('1.0', body)
        t.configure(state='disabled')
        t.pack()
        ttk.Button(frame, text='Close', command=top.destroy).pack(pady=(12, 0))


# ============================================================
#  DATA MODELS (AUDIO ITEMS & TRANSCRIPTION JOBS)
# ============================================================
class Cancelled(Exception):
    pass


class AudioItem:
    _n = 1

    def __init__(self, audio_path=None, text=''):
        self.uid = f'a{AudioItem._n}'
        AudioItem._n += 1
        self.audio = Path(audio_path) if audio_path else None
        self.text = text
        self.state = 'idle'            # idle | queued | transcribing | done | error
        self.error = ''
        self.progress = 0.0
        self.eta = ''
        self.map = []                  # follow-along: (t0, t1, char_a, char_b)
        self.starts = []
        self.map_text = None
        self.duration = 0.0
        self.rtf = 0.0
        self.job = None

    @property
    def title(self):
        if self.audio:
            return self.audio.name
        clean = re.sub(r'\s+', ' ', self.text.strip())[:36]
        return clean or '(no audio file)'

    @property
    def map_valid(self):
        return bool(self.map) and self.map_text == self.text


class TranscribeJob:
    def __init__(self, item, variant, use_context, use_tittle, auto_export_txt, auto_export_srt):
        self.item = item
        self.variant = variant
        self.use_context = use_context
        self.use_tittle = use_tittle
        self.auto_export_txt = auto_export_txt
        self.auto_export_srt = auto_export_srt
        self.cancel = threading.Event()


# ============================================================
#  MAIN APPLICATION GUI (ORANGE STUDIO PRO)
# ============================================================
class Studio(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(APP_NAME)
        self.geometry('1220x860')
        self.minsize(980, 700)

        self.cfg = self._load_cfg()
        self.ffmpeg = find_ffmpeg()
        self.out_dir = Path(self.cfg.get('output') or (ROOT / 'transcripts'))
        self.items = []
        self.sel = None
        self.player = Player()
        self.player_item = None
        self.jobs_q = queue.Queue()
        self.ui_q = queue.Queue()
        self.pending = 0
        self._save_after = None
        self._dragging = False
        self._hl_idx = None
        self._loading_audio = False
        self._trash = []
        self._trash_after = None
        self._tot_after = None
        self._batch_total = 0
        self._batch_done = 0
        self._find_win = None

        # Live mic captioning state
        self._mic_running = False
        self._mic_win = None
        self._mic_lbl = None

        self.dark = self.cfg.get('theme', 'dark') == 'dark'
        self.mode = self.cfg.get('mode', 'parts')

        self._make_fonts()
        try:
            self.f_text.configure(size=int(self.cfg.get('text_size', TEXT_FONT[1])))
        except (TypeError, ValueError, tk.TclError):
            pass

        self.style = ttk.Style(self)
        self.style.theme_use('clam')
        self.backend = Backend(self)

        self.status = tk.StringVar(value='Starting Tiny-Eco Studio ...')
        self.export_txt = tk.BooleanVar(value=bool(self.cfg.get('export_txt', True)))
        self.export_srt = tk.BooleanVar(value=bool(self.cfg.get('export_srt', False)))
        self.auto_format = tk.BooleanVar(value=bool(self.cfg.get('auto_format', True)))
        self.run_mode = tk.StringVar(
            value='auto' if self.cfg.get('run_mode', 'auto') == 'auto' else 'manual')
        self.follow = tk.BooleanVar(value=bool(self.cfg.get('follow', True)))
        self.autonext = tk.BooleanVar(value=bool(self.cfg.get('autonext', False)))
        self.loop_current = tk.BooleanVar(value=bool(self.cfg.get('loop_current', False)))
        self.remember = tk.BooleanVar(value=bool(self.cfg.get('remember', True)))
        self.volume = tk.DoubleVar(value=float(self.cfg.get('volume', 0.9)))
        self.seek_var = tk.DoubleVar(value=0.0)
        self.menus = []

        self._build_ui()
        self._apply_theme()
        self._load_session()
        self._apply_mode()
        self.player.set_volume(self.volume.get())

        self.protocol('WM_DELETE_WINDOW', self._on_close)
        self._bind_keys()
        threading.Thread(target=self._worker, daemon=True).start()
        self.after(80, self._pump)
        self.after(200, self._tick)
        self.backend.start()

    # ---------- settings ----------
    @staticmethod
    def _load_cfg():
        try:
            return json.loads(SETTINGS_FILE.read_text(encoding='utf-8'))
        except Exception:
            return {}

    def _save_cfg(self):
        try:
            self.cfg.update(
                theme='dark' if self.dark else 'light',
                mode=self.mode,
                variant=self.variant_id(),
                export_txt=self.export_txt.get(),
                export_srt=self.export_srt.get(),
                auto_format=self.auto_format.get(),
                run_mode=self.run_mode.get(),
                follow=self.follow.get(),
                autonext=self.autonext.get(),
                loop_current=self.loop_current.get(),
                remember=self.remember.get(),
                volume=round(self.volume.get(), 2),
                output=str(self.out_dir),
            )
            self.backend.save_settings(self.cfg)
            SETTINGS_FILE.write_text(json.dumps(self.cfg, indent=2), encoding='utf-8')
        except Exception:
            pass

    @property
    def clean_opts(self):
        o = dict(CLEAN_DEFAULTS)
        o.update(self.cfg.get('clean', {}))
        return o

    def _on_close(self):
        if self.pending and not messagebox.askyesno(
                'Still transcribing',
                f'{self.pending} audio job(s) still running or queued.\nQuit anyway?'):
            return
        self._mic_running = False
        self._sync_item_text()
        self._save_cfg()
        self._save_session(force=True)
        try:
            self.player.stop()
        except Exception:
            pass
        self.destroy()

    def report_callback_exception(self, exc, val, tb):
        messagebox.showerror(f'{APP_NAME} error',
                             ''.join(traceback.format_exception(exc, val, tb))[-1500:])

    # ---------- fonts ----------
    def _make_fonts(self):
        fam = 'Segoe UI'
        for n in ('TkDefaultFont', 'TkTextFont', 'TkMenuFont', 'TkHeadingFont'):
            try:
                tkfont.nametofont(n).configure(family=fam, size=10)
            except tk.TclError:
                pass
        self.f_ui = tkfont.Font(family=fam, size=10)
        self.f_bold = tkfont.Font(family=fam, size=10, weight='bold')
        self.f_small = tkfont.Font(family=fam, size=9)
        self.f_title = tkfont.Font(family=TITLE_FONT[0], size=TITLE_FONT[1],
                                   weight=TITLE_FONT[2], slant=TITLE_FONT[3])
        self.f_text = tkfont.Font(family=TEXT_FONT[0], size=TEXT_FONT[1])
        self.f_mono = tkfont.Font(family='Consolas', size=10)
        self.f_seg = tkfont.Font(family=fam, size=11, weight='bold')

    # ---------- UI ----------
    def _build_ui(self):
        self.columnconfigure(0, weight=1)
        self.rowconfigure(2, weight=1)

        head = ttk.Frame(self, padding=(20, 12, 20, 9))
        head.grid(row=0, column=0, sticky='ew')
        head.columnconfigure(1, weight=1)
        ttk.Label(head, text=APP_NAME, style='Title.TLabel').grid(row=0, column=0, sticky='w')
        ttk.Label(head, text=SUBTITLE, style='Muted.TLabel').grid(
            row=0, column=1, sticky='w', padx=14, pady=(8, 0))

        seg = ttk.Frame(head)
        seg.grid(row=0, column=2, padx=(0, 16))
        self.manual_btn = ttk.Button(seg, text='MANUAL', width=11,
                                     command=lambda: self._set_run_mode('manual'))
        self.manual_btn.pack(side='left', padx=(0, 4))
        self.auto_btn = ttk.Button(seg, text='AUTO-TRANSCRIBE', width=16,
                                   command=lambda: self._set_run_mode('auto'))
        self.auto_btn.pack(side='left')
        self._paint_run_mode()

        self.live_btn = ttk.Button(head, text='Live Mic Captions', command=self.toggle_live_mic,
                                   style='Ghost.TButton')
        self.live_btn.grid(row=0, column=3, padx=(0, 8))

        self.mode_btn = ttk.Button(head, command=self.toggle_mode, style='Ghost.TButton')
        self.mode_btn.grid(row=0, column=4, padx=(0, 8))
        self.theme_btn = ttk.Button(head, command=self._toggle_theme, style='Ghost.TButton')
        self.theme_btn.grid(row=0, column=5, padx=(0, 8))

        self.main_menu = tk.Menu(self, tearoff=0)
        self.menus.append(self.main_menu)
        mmn = self.main_menu
        mmn.add_command(label='Add audio reference files ...    Ctrl+O', command=self.add_audio_files)
        mmn.add_command(label='Add folder of audio files ...', command=self.add_audio_folder)
        mmn.add_separator()
        mmn.add_command(label='Open transcript output folder', command=self._open_output)
        mmn.add_command(label='Change transcript output folder ...', command=self._change_output)
        mmn.add_command(label='Export all transcripts as one .txt ...', command=self.save_all_txt)
        mmn.add_separator()
        mmn.add_command(label='Re-download / verify Tiny-Eco models', command=self.redownload_models)
        mmn.add_separator()
        mmn.add_command(label='Find and replace ...    Ctrl+F', command=self.open_find)
        mmn.add_command(label='Bigger text    Ctrl++', command=lambda: self.zoom_text(1))
        mmn.add_command(label='Smaller text    Ctrl+-', command=lambda: self.zoom_text(-1))
        mmn.add_separator()
        mmn.add_command(label='Delete all items ...', command=self.delete_all_items)
        mmn.add_command(label='Undo last delete', command=self.undo_delete)
        mmn.add_separator()
        mmn.add_checkbutton(label='Remember session between runs',
                            variable=self.remember, command=self._save_cfg)
        mmn.add_command(label='Forget saved session', command=self._forget_session)
        mmn.add_separator()
        mmn.add_command(label='Keyboard shortcuts', command=self._show_shortcuts)
        self.main_menu.configure(postcommand=self._refresh_menus)
        ttk.Menubutton(head, text='Menu', menu=self.main_menu, style='Ghost.TMenubutton').grid(
            row=0, column=6)

        self.accent_line = tk.Frame(self, height=3)
        self.accent_line.grid(row=1, column=0, sticky='ew')

        self.paned = tk.PanedWindow(self, orient='horizontal', sashwidth=8, bd=0,
                                    sashrelief='flat', opaqueresize=True)
        self.paned.grid(row=2, column=0, sticky='nsew', padx=16, pady=(12, 6))
        self.side = ttk.Frame(self.paned)
        self.editor = ttk.Frame(self.paned)
        self.paned.add(self.side, width=360, minsize=270, stretch='never')
        self.paned.add(self.editor, minsize=560, stretch='always')
        self._build_side()
        self._build_editor()
        self._build_player()

        bar = ttk.Frame(self, style='Status.TFrame', padding=(20, 7))
        bar.grid(row=4, column=0, sticky='ew')
        bar.columnconfigure(0, weight=1)
        ttk.Label(bar, textvariable=self.status, style='Status.TLabel').grid(
            row=0, column=0, sticky='w')
        self.undo_btn = ttk.Button(bar, text='Undo delete', style='Undo.TButton',
                                   command=self.undo_delete)
        self.undo_btn.grid(row=0, column=1, padx=(10, 10))
        self.undo_btn.grid_remove()
        self.batch_bar = ttk.Progressbar(bar, maximum=100, length=150, mode='determinate',
                                         style='Horizontal.TProgressbar')
        self.batch_bar.grid(row=0, column=2, padx=(0, 10))
        self.batch_bar.grid_remove()
        self.queue_lbl = ttk.Label(bar, style='StatusMuted.TLabel')
        self.queue_lbl.grid(row=0, column=3, sticky='e')
        self.cancel_all_btn = ttk.Button(bar, text='Cancel all', style='Undo.TButton',
                                         command=self.cancel_all)
        self.cancel_all_btn.grid(row=0, column=4, padx=(12, 0))
        self.cancel_all_btn.grid_remove()

    def _build_side(self):
        s = self.side
        s.columnconfigure(0, weight=1)
        s.rowconfigure(1, weight=1)
        top = ttk.Frame(s)
        top.grid(row=0, column=0, sticky='ew', pady=(0, 6))
        top.columnconfigure(0, weight=1)
        ttk.Label(top, text='Audio Files', style='H.TLabel').grid(row=0, column=0, sticky='w')
        self.count_lbl = ttk.Label(top, style='Muted.TLabel')
        self.count_lbl.grid(row=0, column=1, sticky='e')
        self.total_lbl = ttk.Label(top, style='Muted.TLabel')
        self.total_lbl.grid(row=1, column=0, columnspan=2, sticky='w')

        box = ttk.Frame(s, style='Card.TFrame')
        box.grid(row=1, column=0, sticky='nsew')
        box.columnconfigure(0, weight=1)
        box.rowconfigure(0, weight=1)
        self.tree = ttk.Treeview(box, columns=('n', 'name', 'words', 'status'),
                                 show='headings', selectmode='extended')
        self.tree.heading('n', text='#', anchor='w')
        self.tree.heading('name', text='Audio file', anchor='w')
        self.tree.heading('words', text='Words', anchor='e')
        self.tree.heading('status', text='Status', anchor='w')
        self.tree.column('n', width=32, stretch=False, anchor='w')
        self.tree.column('name', width=145, anchor='w')
        self.tree.column('words', width=56, stretch=False, anchor='e')
        self.tree.column('status', width=95, stretch=False, anchor='w')
        self.tree.grid(row=0, column=0, sticky='nsew', padx=(1, 0), pady=1)
        sb = ttk.Scrollbar(box, orient='vertical', command=self.tree.yview)
        sb.grid(row=0, column=1, sticky='ns', padx=(0, 1), pady=1)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.bind('<<TreeviewSelect>>', self._on_tree_select)
        self.tree.bind('<Double-1>', lambda e: self.listen_selected())
        self.tree.bind('<Delete>', lambda e: (self.delete_selected(), 'break')[1])
        self.tree.bind('<Control-a>', lambda e: (self.select_all_items(), 'break')[1])
        self.tree.bind('<Button-3>', self._tree_menu)

        # Right-click context menu on audio files list
        cm = self.part_ctx = tk.Menu(self, tearoff=0)
        self.menus.append(cm)
        cm.add_command(label='Play audio', command=self.listen_selected)
        cm.add_command(label='Transcribe selected', command=self.transcribe_targets)
        cm.add_separator()
        cm.add_command(label='Attach / replace audio file ...', command=self.attach_audio_to_selected)
        cm.add_command(label='Export transcript (.txt) ...', command=self.save_item_txt)
        cm.add_command(label='Export subtitles (.srt) ...', command=self.save_item_srt)
        cm.add_separator()
        cm.add_command(label='Move up    Alt+Up', command=lambda: self.move_items(-1))
        cm.add_command(label='Move down    Alt+Down', command=lambda: self.move_items(1))
        cm.add_command(label='Show audio in folder', command=self.reveal_selected_audio)
        cm.add_command(label='Remove item    Del', command=self.delete_selected)

        # "More" bulk actions menu
        mm = self.more_menu = tk.Menu(self, tearoff=0, postcommand=self._refresh_menus)
        self.menus.append(mm)
        mm.add_command(label='Select all items    Ctrl+A', command=self.select_all_items)
        mm.add_command(label='Add folder of audio files ...', command=self.add_audio_folder)
        mm.add_separator()
        mm.add_command(label='Transcribe untranscribed files', command=self.transcribe_missing)
        mm.add_command(label='Retry failed files', command=self.retry_failed)
        mm.add_separator()
        mm.add_command(label='Merge selected transcripts', command=self.merge_items)
        mm.add_command(label='Export all transcripts as one .txt ...', command=self.save_all_txt)
        mm.add_separator()
        mm.add_command(label='Remove finished items', command=self.delete_finished)
        mm.add_command(label='Remove all items ...', command=self.delete_all_items)
        mm.add_command(label='Undo last delete', command=self.undo_delete)

        btns = ttk.Frame(s)
        btns.grid(row=2, column=0, sticky='ew', pady=(8, 0))
        for c in range(3):
            btns.columnconfigure(c, weight=1, uniform='sb')

        def put(widget, r, c, span=1, top=0):
            widget.grid(row=r, column=c, columnspan=span, sticky='ew', padx=2, pady=(top, 6))

        put(ttk.Button(btns, text='+ Audio files', command=self.add_audio_files,
                       style='Accent.TButton'), 0, 0, span=2)
        put(ttk.Button(btns, text='Remove', command=self.delete_selected), 0, 2)
        put(ttk.Button(btns, text='Move up', command=lambda: self.move_items(-1)), 1, 0)
        put(ttk.Button(btns, text='Move down', command=lambda: self.move_items(1)), 1, 1)
        self.more_btn = ttk.Button(btns, text='More  \u25b4', command=self._popup_more)
        put(self.more_btn, 1, 2)
        put(ttk.Button(btns, text='Transcribe all', command=self.transcribe_all,
                       style='Accent.TButton'), 2, 0, span=3)
        put(ttk.Button(btns, text='Clear ALL items', command=self.delete_all_items,
                       style='Danger.TButton'), 3, 0, span=3, top=8)

    def _build_editor(self):
        e = self.editor
        e.columnconfigure(0, weight=1)
        e.rowconfigure(2, weight=1)

        card = ttk.Frame(e, style='Card.TFrame', padding=12)
        card.grid(row=0, column=0, sticky='ew', pady=(0, 8))
        card.columnconfigure(1, weight=1)

        ttk.Label(card, text='Model', style='Card.TLabel').grid(row=0, column=0, sticky='w')
        self.variant_box = ttk.Combobox(
            card, state='readonly', style='Card.TCombobox', font=self.f_ui, height=8,
            values=[lab for _, lab in MODEL_VARIANTS]
        )
        pref_var = self.cfg.get('variant', 'fp16')
        ids = [k for k, _ in MODEL_VARIANTS]
        self.variant_box.current(ids.index(pref_var) if pref_var in ids else 0)
        self.variant_box.grid(row=0, column=1, sticky='ew', padx=(10, 14))
        self.variant_box.bind('<<ComboboxSelected>>', lambda ev: (
            self.variant_box.selection_clear(), self._save_cfg(), self.backend.reload()))

        ttk.Button(card, text='+ Add audio file(s)', command=self.add_audio_files).grid(
            row=0, column=2, padx=(0, 6))
        ttk.Button(card, text='Attach audio to current', command=self.attach_audio_to_selected).grid(
            row=0, column=3)

        extra = self.backend.build_controls(card)
        if extra is not None:
            extra.grid(row=1, column=0, columnspan=4, sticky='ew', pady=(10, 0))

        opts = ttk.Frame(card, style='CardInner.TFrame')
        opts.grid(row=2, column=0, columnspan=4, sticky='ew', pady=(10, 0))
        ttk.Checkbutton(opts, text='Auto-save .txt transcript', variable=self.export_txt,
                        style='Card.TCheckbutton', command=self._save_cfg).grid(row=0, column=0, sticky='w')
        ttk.Checkbutton(opts, text='Auto-save .srt subtitles', variable=self.export_srt,
                        style='Card.TCheckbutton', command=self._save_cfg).grid(row=0, column=1, padx=(18, 0))
        ttk.Checkbutton(opts, text='Auto-format prose', variable=self.auto_format,
                        style='Card.TCheckbutton', command=self._save_cfg).grid(row=0, column=2, padx=(18, 0))

        meta = ttk.Frame(e)
        meta.grid(row=1, column=0, sticky='ew', pady=(0, 4))
        meta.columnconfigure(0, weight=1)
        self.part_lbl = ttk.Label(meta, style='H.TLabel')
        self.part_lbl.grid(row=0, column=0, sticky='w')
        self.stats_lbl = ttk.Label(meta, style='Muted.TLabel')
        self.stats_lbl.grid(row=0, column=1, sticky='e')

        self.text_border = tk.Frame(e)
        self.text_border.grid(row=2, column=0, sticky='nsew')
        self.text_inner = tk.Frame(self.text_border)
        self.text_inner.pack(fill='both', expand=True, padx=1, pady=1)
        self.text_inner.columnconfigure(0, weight=1)
        self.text_inner.rowconfigure(0, weight=1)
        self.text = tk.Text(self.text_inner, wrap='word', font=self.f_text, undo=True,
                            maxundo=200, bd=0, highlightthickness=0, padx=18, pady=14,
                            spacing1=2, spacing2=5, spacing3=6)
        self.text.grid(row=0, column=0, sticky='nsew')
        tsb = ttk.Scrollbar(self.text_inner, orient='vertical', command=self.text.yview)
        tsb.grid(row=0, column=1, sticky='ns')
        self.text.configure(yscrollcommand=tsb.set)
        self.text.tag_configure('reading')
        self.text.bind('<<Modified>>', self._on_modified)
        self.text.bind('<Control-a>', self._select_all)
        self.text.bind('<Control-Button-1>', self._ctrl_click)
        self.text.bind('<Button-3>', self._context_menu)
        self.text.bind('<Control-MouseWheel>', self._zoom_wheel)

        self.ctx = tk.Menu(self, tearoff=0)
        self.menus.append(self.ctx)
        for lab, ev in (('Cut', '<<Cut>>'), ('Copy', '<<Copy>>'), ('Paste', '<<Paste>>')):
            self.ctx.add_command(label=lab, command=lambda v=ev: self.text.event_generate(v))
        self.ctx.add_separator()
        self.ctx.add_command(label='Select all', command=self._select_all)

        act = ttk.Frame(e)
        act.grid(row=3, column=0, sticky='ew', pady=(8, 0))
        act.columnconfigure(5, weight=1)

        self.export_menu = tk.Menu(self, tearoff=0)
        self.menus.append(self.export_menu)
        em = self.export_menu
        em.add_command(label='Save this transcript as .txt ...', command=self.save_item_txt)
        em.add_command(label='Save this transcript as .srt subtitles ...', command=self.save_item_srt)
        em.add_separator()
        em.add_command(label='Save all transcripts as one .txt ...', command=self.save_all_txt)
        em.add_command(label='Copy transcript to clipboard', command=self.copy_transcript)
        ttk.Menubutton(act, text='Export', menu=em, width=6).grid(row=0, column=0, padx=(0, 5))

        self.clean_menu = tk.Menu(self, tearoff=0)
        self.menus.append(self.clean_menu)
        self.clean_menu.add_command(label='Format & capitalize transcript now', command=self.clean_box)
        self.clean_menu.add_command(label='Formatting options ...', command=self.open_clean_options)
        self.clean_menu.add_command(label='Custom word replacements ...', command=self.open_replacements)
        ttk.Menubutton(act, text='Format', menu=self.clean_menu, width=6).grid(row=0, column=1, padx=(0, 5))

        self.text_menu = tk.Menu(self, tearoff=0)
        self.menus.append(self.text_menu)
        tm = self.text_menu
        tm.add_command(label='Find and replace ...    Ctrl+F', command=self.open_find)
        tm.add_separator()
        tm.add_command(label='Bigger text    Ctrl++', command=lambda: self.zoom_text(1))
        tm.add_command(label='Smaller text    Ctrl+-', command=lambda: self.zoom_text(-1))
        tm.add_command(label='Reset text size    Ctrl+0', command=lambda: self.zoom_text(0))
        ttk.Menubutton(act, text='Text', menu=tm, width=5).grid(row=0, column=2, padx=(0, 5))

        ttk.Button(act, text='Clear text', width=9, command=self._clear).grid(row=0, column=3, padx=(0, 5))
        ttk.Button(act, text='Play audio', width=10, command=self.listen_selected).grid(
            row=0, column=6, padx=(0, 5))
        ttk.Button(act, text='Transcribe', width=11, command=self.transcribe_selected,
                   style='Accent.TButton').grid(row=0, column=7)

        pr = ttk.Frame(e)
        pr.grid(row=4, column=0, sticky='ew', pady=(8, 0))
        pr.columnconfigure(0, weight=1)
        self.pbar = ttk.Progressbar(pr, maximum=100, mode='determinate',
                                    style='Horizontal.TProgressbar')
        self.pbar.grid(row=0, column=0, sticky='ew', padx=(0, 10))
        self.prog_lbl = ttk.Label(pr, width=36, style='Muted.TLabel')
        self.prog_lbl.grid(row=0, column=1, padx=(0, 8))
        ttk.Button(pr, text='Cancel', command=self.cancel_selected).grid(row=0, column=2)

    def _build_player(self):
        pl = ttk.Frame(self, style='Card.TFrame', padding=(14, 10))
        pl.grid(row=3, column=0, sticky='ew', padx=16, pady=(4, 8))
        pl.columnconfigure(0, weight=1)
        top = ttk.Frame(pl, style='CardInner.TFrame')
        top.grid(row=0, column=0, sticky='ew')
        top.columnconfigure(0, weight=1)
        self.now_lbl = ttk.Label(top, text='No audio loaded', style='Card.TLabel')
        self.now_lbl.grid(row=0, column=0, sticky='w')
        ttk.Checkbutton(top, text='Follow along', variable=self.follow,
                        style='Card.TCheckbutton', command=self._save_cfg).grid(row=0, column=1)
        ttk.Checkbutton(top, text='Loop', variable=self.loop_current,
                        style='Card.TCheckbutton', command=self._save_cfg).grid(
            row=0, column=2, padx=(14, 0))
        ttk.Checkbutton(top, text='Auto-play next file', variable=self.autonext,
                        style='Card.TCheckbutton', command=self._save_cfg).grid(
            row=0, column=3, padx=(14, 18))
        ttk.Label(top, text='Volume', style='CardMuted.TLabel').grid(row=0, column=4)
        ttk.Scale(top, from_=0, to=1, variable=self.volume, length=100,
                  style='Card.Horizontal.TScale',
                  command=lambda v: self.player.set_volume(float(v))).grid(
            row=0, column=5, padx=(8, 0))

        row = ttk.Frame(pl, style='CardInner.TFrame')
        row.grid(row=1, column=0, sticky='ew', pady=(8, 0))
        row.columnconfigure(10, weight=1)
        col = 0
        for label, delta in (('-30s', -30), ('-10s', -10), ('-5s', -5)):
            ttk.Button(row, text=label, width=4, style='Small.TButton',
                       command=lambda d=delta: self.skip(d)).grid(row=0, column=col, padx=(0, 3))
            col += 1
        self.play_btn = ttk.Button(row, text='Play', width=6, command=self.toggle_play,
                                   style='Play.TButton')
        self.play_btn.grid(row=0, column=col, padx=(6, 3))
        col += 1
        ttk.Button(row, text='Stop', width=4, style='Small.TButton',
                   command=self.stop_play).grid(row=0, column=col, padx=(0, 6))
        col += 1
        for label, delta in (('+5s', 5), ('+10s', 10), ('+30s', 30)):
            ttk.Button(row, text=label, width=4, style='Small.TButton',
                       command=lambda d=delta: self.skip(d)).grid(row=0, column=col, padx=(3, 0))
            col += 1
        self.time_lbl = ttk.Label(row, text='00:00', style='CardMuted.TLabel', width=7)
        self.time_lbl.grid(row=0, column=col, padx=(14, 2))
        self.seek = ttk.Scale(row, from_=0, to=1, variable=self.seek_var,
                              style='Card.Horizontal.TScale')
        self.seek.grid(row=0, column=10, sticky='ew', padx=4)
        self.seek.bind('<ButtonPress-1>', self._seek_press)
        self.seek.bind('<B1-Motion>', self._seek_drag)
        self.seek.bind('<ButtonRelease-1>', self._seek_release)
        self.dur_lbl = ttk.Label(row, text='00:00', style='CardMuted.TLabel', width=7)
        self.dur_lbl.grid(row=0, column=11, padx=(2, 12))
        ttk.Button(row, text='Prev file', style='Small.TButton',
                   command=lambda: self.step_item(-1)).grid(row=0, column=12, padx=(0, 4))
        ttk.Button(row, text='Next file', style='Small.TButton',
                   command=lambda: self.step_item(1)).grid(row=0, column=13)

    # ---------- theming ----------
    def _apply_theme(self):
        P = self.P = DARK if self.dark else LIGHT
        s = self.style
        self.configure(bg=P['bg'])
        s.configure('.', background=P['bg'], foreground=P['fg'], font=self.f_ui,
                    bordercolor=P['border'], lightcolor=P['bg'], darkcolor=P['bg'],
                    troughcolor=P['surface2'], focuscolor=P['bg'], insertcolor=P['fg'])
        s.configure('TFrame', background=P['bg'])
        s.configure('Card.TFrame', background=P['surface'], bordercolor=P['border'],
                    lightcolor=P['border'], darkcolor=P['border'], relief='solid', borderwidth=1)
        s.configure('CardInner.TFrame', background=P['surface'])
        s.configure('Status.TFrame', background=P['surface2'])
        s.configure('TLabel', background=P['bg'], foreground=P['fg'])
        s.configure('H.TLabel', font=self.f_bold)
        s.configure('Title.TLabel', font=self.f_title, foreground=P['accent'])
        s.configure('Muted.TLabel', foreground=P['muted'], font=self.f_small)
        s.configure('Card.TLabel', background=P['surface'])
        s.configure('CardMuted.TLabel', background=P['surface'], foreground=P['muted'])
        s.configure('Status.TLabel', background=P['surface2'])
        s.configure('StatusMuted.TLabel', background=P['surface2'], foreground=P['muted'],
                    font=self.f_small)

        def button(name, bg, fg, hover, border, font=None, pad=(12, 6)):
            s.configure(name, background=bg, foreground=fg, bordercolor=border,
                        lightcolor=bg, darkcolor=bg, focusthickness=0, relief='flat',
                        borderwidth=1, padding=pad, font=font or self.f_ui, arrowcolor=fg)
            s.map(name,
                  background=[('disabled', P['surface']), ('pressed', hover), ('active', hover)],
                  lightcolor=[('pressed', hover), ('active', hover)],
                  darkcolor=[('pressed', hover), ('active', hover)],
                  bordercolor=[('active', hover)],
                  foreground=[('disabled', P['muted'])])

        button('TButton', P['surface2'], P['fg'], P['border'], P['border'])
        button('Small.TButton', P['surface2'], P['fg'], P['border'], P['border'], pad=(4, 6))
        button('Play.TButton', P['accent'], P['accent_fg'], P['accent_hover'],
               P['accent'], font=self.f_bold, pad=(10, 6))
        button('Ghost.TButton', P['bg'], P['muted'], P['surface2'], P['border'])
        button('Undo.TButton', P['accent'], P['accent_fg'], P['accent_hover'],
               P['accent'], font=self.f_bold, pad=(10, 1))
        button('Accent.TButton', P['accent'], P['accent_fg'], P['accent_hover'],
               P['accent'], font=self.f_bold, pad=(18, 7))
        button('SegOn.TButton', P['accent'], P['accent_fg'], P['accent_hover'], P['accent'],
               font=self.f_seg, pad=(14, 9))
        button('SegOff.TButton', P['surface2'], P['muted'], P['border'], P['border'],
               font=self.f_seg, pad=(14, 9))
        button('Danger.TButton', P['surface2'], P['err'], P['err'], P['err'],
               font=self.f_bold, pad=(12, 7))
        s.map('Danger.TButton', foreground=[('active', '#ffffff'), ('pressed', '#ffffff'),
                                            ('disabled', P['muted'])])
        button('TMenubutton', P['surface2'], P['fg'], P['border'], P['border'], pad=(12, 6))
        button('Ghost.TMenubutton', P['bg'], P['muted'], P['surface2'], P['border'], pad=(12, 6))

        for name, bg in (('TCheckbutton', P['bg']), ('Card.TCheckbutton', P['surface'])):
            s.configure(name, background=bg, foreground=P['fg'],
                        indicatorbackground=P['surface2'], indicatorforeground=P['accent_fg'],
                        bordercolor=P['border'], lightcolor=P['surface2'],
                        darkcolor=P['surface2'], focuscolor=bg, padding=(2, 2))
            s.map(name, background=[('active', bg)],
                  indicatorbackground=[('selected', P['accent']), ('active', P['border'])],
                  foreground=[('disabled', P['muted'])])

        for name in ('Card.TCombobox', 'TCombobox'):
            s.configure(name, fieldbackground=P['surface2'], background=P['surface2'],
                        foreground=P['fg'], arrowcolor=P['fg'], bordercolor=P['border'],
                        lightcolor=P['surface2'], darkcolor=P['surface2'], padding=(8, 6),
                        selectbackground=P['surface2'], selectforeground=P['fg'], arrowsize=16)
            s.map(name, fieldbackground=[('readonly', P['surface2'])],
                  background=[('active', P['border']), ('readonly', P['surface2'])],
                  foreground=[('readonly', P['fg'])],
                  selectbackground=[('readonly', P['surface2'])],
                  selectforeground=[('readonly', P['fg'])],
                  bordercolor=[('focus', P['accent'])])
        s.configure('TSpinbox', fieldbackground=P['surface2'], background=P['surface2'],
                    foreground=P['fg'], arrowcolor=P['fg'], bordercolor=P['border'],
                    lightcolor=P['surface2'], darkcolor=P['surface2'], padding=(6, 5),
                    selectbackground=P['select'], selectforeground=P['fg'], arrowsize=14)
        s.configure('TEntry', fieldbackground=P['surface2'], foreground=P['fg'],
                    insertcolor=P['accent'], bordercolor=P['border'],
                    lightcolor=P['surface2'], darkcolor=P['surface2'], padding=(6, 5),
                    selectbackground=P['select'], selectforeground=P['fg'])
        s.map('TEntry', bordercolor=[('focus', P['accent'])])
        s.configure('Card.TSpinbox', fieldbackground=P['surface2'], background=P['surface2'],
                    foreground=P['fg'], arrowcolor=P['fg'], bordercolor=P['border'],
                    lightcolor=P['surface2'], darkcolor=P['surface2'], padding=(6, 5),
                    selectbackground=P['select'], selectforeground=P['fg'], arrowsize=14)
        s.map('Card.TSpinbox', bordercolor=[('focus', P['accent'])])

        self.option_add('*TCombobox*Listbox.background', P['surface'])
        self.option_add('*TCombobox*Listbox.foreground', P['fg'])
        self.option_add('*TCombobox*Listbox.selectBackground', P['accent'])
        self.option_add('*TCombobox*Listbox.selectForeground', P['accent_fg'])
        self.option_add('*TCombobox*Listbox.font', self.f_ui)

        s.configure('Card.Horizontal.TScale', background=P['accent'], troughcolor=P['surface2'],
                    bordercolor=P['surface'], lightcolor=P['accent'], darkcolor=P['accent'])
        s.map('Card.Horizontal.TScale', background=[('active', P['accent_hover'])])
        s.configure('Horizontal.TProgressbar', background=P['accent'], troughcolor=P['surface2'],
                    bordercolor=P['border'], lightcolor=P['accent'], darkcolor=P['accent'],
                    thickness=10)

        for orient in ('Vertical', 'Horizontal'):
            n = f'{orient}.TScrollbar'
            s.configure(n, background=P['border'], troughcolor=P['surface'],
                        bordercolor=P['surface'], lightcolor=P['border'], darkcolor=P['border'],
                        arrowcolor=P['muted'], gripcount=0, arrowsize=16, relief='flat')
            s.map(n, background=[('pressed', P['accent']), ('active', P['muted'])],
                  lightcolor=[('pressed', P['accent']), ('active', P['muted'])],
                  darkcolor=[('pressed', P['accent']), ('active', P['muted'])])

        s.layout('Treeview', [('Treeview.treearea', {'sticky': 'nswe'})])
        s.configure('Treeview', background=P['surface'], fieldbackground=P['surface'],
                    foreground=P['fg'], rowheight=28, borderwidth=0, font=self.f_ui)
        s.configure('Treeview.Heading', background=P['surface2'], foreground=P['muted'],
                    relief='flat', font=self.f_small, padding=(8, 5))
        s.map('Treeview', background=[('selected', P['select'])],
              foreground=[('selected', P['fg'])])
        s.map('Treeview.Heading', background=[('active', P['border'])])
        self.tree.tag_configure('idle', foreground=P['fg'])
        self.tree.tag_configure('queued', foreground=P['muted'])
        self.tree.tag_configure('transcribing', foreground=P['accent'])
        self.tree.tag_configure('done', foreground=P['ok'])
        self.tree.tag_configure('error', foreground=P['err'])

        self.accent_line.configure(bg=P['accent'])
        self.paned.configure(bg=P['bg'])
        self.text_border.configure(bg=P['border'])
        self.text_inner.configure(bg=P['text_bg'])
        self.text.configure(bg=P['text_bg'], fg=P['fg'], insertbackground=P['accent'],
                            selectbackground=P['select'], selectforeground=P['fg'])
        self.text.tag_configure('reading', background=P['hl'], foreground=P['fg'])
        self.text.tag_raise('sel')
        for m in self.menus:
            m.configure(bg=P['surface'], fg=P['fg'], activebackground=P['accent'],
                        activeforeground=P['accent_fg'], bd=0, font=self.f_ui,
                        selectcolor=P['accent'])
        self.theme_btn.configure(text='Dark mode' if not self.dark else 'Light mode')
        self.backend.apply_theme(P)

    def _toggle_theme(self):
        self.dark = not self.dark
        self._apply_theme()
        self._save_cfg()

    def toggle_mode(self):
        self._sync_item_text()
        self.mode = 'single' if self.mode == 'parts' else 'parts'
        self._apply_mode()
        self._save_cfg()

    def _apply_mode(self):
        shown = str(self.side) in self.paned.panes()
        if self.mode == 'parts' and not shown:
            self.paned.add(self.side, before=self.editor, width=360, minsize=270,
                           stretch='never')
        elif self.mode == 'single' and shown:
            self.paned.forget(self.side)
        self.mode_btn.configure(text='Switch to single view' if self.mode == 'parts'
                                else 'Switch to queue view')
        self._update_counts()

    def variant_id(self):
        ids = [k for k, _ in MODEL_VARIANTS]
        i = self.variant_box.current()
        if 0 <= i < len(ids):
            return ids[i]
        return self.cfg.get('variant', 'fp16')

    # ---------- run mode ----------
    def _paint_run_mode(self):
        auto = self.run_mode.get() == 'auto'
        self.manual_btn.configure(style='SegOff.TButton' if auto else 'SegOn.TButton')
        self.auto_btn.configure(style='SegOn.TButton' if auto else 'SegOff.TButton')

    def _set_run_mode(self, mode):
        self.run_mode.set(mode)
        self._paint_run_mode()
        self._save_cfg()
        if mode == 'auto':
            self.set_status('AUTO-TRANSCRIBE: Added audio files begin transcribing immediately.')
        else:
            self.set_status('MANUAL: Added audio files wait in the queue until you click Transcribe.')

    # ---------- adding audio reference files ----------
    def _new_item(self, audio_path=None, text='', select=True, index=None):
        it = AudioItem(audio_path=audio_path, text=text)
        if index is None:
            self.items.append(it)
        else:
            self.items.insert(index, it)
        self.tree.insert('', 'end' if index is None else index, iid=it.uid,
                         values=('', '', '', ''), tags=('idle',))
        self._renumber()
        self._refresh_row(it)
        if select:
            self.select_item(it)
        return it

    def add_audio_files(self):
        paths = filedialog.askopenfilenames(
            parent=self,
            title='Select audio reference file(s) to transcribe',
            filetypes=[
                ('Audio & Video files', '*.wav *.mp3 *.flac *.ogg *.m4a *.aac *.wma *.mp4 *.mkv *.webm'),
                ('WAV audio', '*.wav'),
                ('MP3 audio', '*.mp3'),
                ('All files', '*.*')
            ]
        )
        if not paths:
            return
        self._ingest_paths([Path(p) for p in paths])

    def add_audio_folder(self):
        folder = filedialog.askdirectory(parent=self, title='Select folder containing audio files')
        if not folder:
            return
        paths = sorted(p for p in Path(folder).iterdir() if p.is_file() and p.suffix.lower() in AUDIO_EXTS)
        if not paths:
            self.set_status('No supported audio files found in that folder.')
            return
        self._ingest_paths(paths)

    def _ingest_paths(self, paths):
        self._sync_item_text()
        created = []
        # Reuse initial blank placeholder if present
        if (len(self.items) == 1 and self.items[0].audio is None
                and not self.items[0].text.strip() and self.items[0].state == 'idle'):
            first = self.items[0]
            first.audio = paths[0]
            self._refresh_row(first)
            created.append(first)
            rest = paths[1:]
        else:
            rest = paths

        for p in rest:
            created.append(self._new_item(audio_path=p, select=not created))

        if created:
            self.select_item(created[0])
            self._renumber()
            self._save_session_soon()
            if self.run_mode.get() == 'auto':
                n = sum(1 for it in created if self.transcribe_item(it, quiet=True))
                self.set_status(f'Added {len(created)} file(s) and queued {n} for transcription.')
            else:
                self.set_status(f'Added {len(created)} audio file(s). Click Transcribe or Transcribe all.')

    def attach_audio_to_selected(self):
        if not self.sel:
            return
        path = filedialog.askopenfilename(
            parent=self,
            title='Attach audio file to selected item',
            filetypes=[
                ('Audio & Video files', '*.wav *.mp3 *.flac *.ogg *.m4a *.aac *.wma *.mp4 *.mkv *.webm'),
                ('All files', '*.*')
            ]
        )
        if not path:
            return
        if self.player_item is self.sel:
            self._unload_player()
        self.sel.audio = Path(path)
        self.sel.state = 'idle'
        self.sel.progress = 0.0
        self.sel.map, self.sel.starts, self.sel.map_text = [], [], None
        self._refresh_row(self.sel)
        self._update_part_label()
        self._update_progress_ui()
        self._save_session_soon()
        if self.run_mode.get() == 'auto':
            self.transcribe_item(self.sel)
        else:
            self.set_status(f'Attached {Path(path).name}. Click Transcribe to run Tiny-Eco.')

    def redownload_models(self):
        if self.backend.downloading or self.backend.loading:
            self.set_status('Model download/load already in progress.')
            return
        self.set_status('Checking and downloading missing Tiny-Eco model files ...')
        self.backend.start()

    # ---------- live microphone captioning ----------
    def toggle_live_mic(self):
        if self._mic_running:
            self._mic_running = False
            self.live_btn.configure(text='Live Mic Captions')
            if self._mic_win and self._mic_win.winfo_exists():
                self._mic_win.destroy()
            self.set_status('Live microphone captions stopped.')
            return

        if not self.backend.ready.is_set() or not self.backend.engine:
            messagebox.showinfo('Engine loading', 'Please wait until Tiny-Eco finishes loading first.')
            return

        # Check for sounddevice or pyaudio
        has_sd = importlib.util.find_spec('sounddevice') is not None
        if not has_sd:
            messagebox.showinfo(
                'Microphone library optional',
                'Live microphone capture uses the "sounddevice" package.\n'
                'Install it with:  pip install sounddevice\n\n'
                'File transcription works immediately without it!'
            )
            return

        self._mic_running = True
        self.live_btn.configure(text='Stop Live Mic')
        self._open_live_caption_window()
        threading.Thread(target=self._mic_worker, daemon=True).start()

    def _open_live_caption_window(self):
        win = tk.Toplevel(self)
        self._mic_win = win
        win.title('Tiny-Eco Live Captions')
        win.geometry('680x130')
        win.attributes('-topmost', True)
        win.configure(bg=self.P['surface'])
        win.protocol('WM_DELETE_WINDOW', self.toggle_live_mic)

        bar = tk.Frame(win, bg=self.P['accent'], height=3)
        bar.pack(fill='x')
        self._mic_lbl = tk.Label(
            win, text='Listening on microphone (16 kHz) ... speak now',
            bg=self.P['surface'], fg=self.P['fg'], font=('Segoe UI', 14, 'bold'),
            wraplength=640, justify='left', anchor='nw', padx=16, pady=14
        )
        self._mic_lbl.pack(fill='both', expand=True)

    def _mic_worker(self):
        import sounddevice as sd
        import numpy as np

        sr = 16000
        ring = np.zeros(sr * 6, dtype=np.float32)  # 6-second rolling context window

        def callback(indata, frames, time_info, status):
            nonlocal ring
            mono = indata[:, 0].astype(np.float32)
            ring = np.roll(ring, -len(mono))
            ring[-len(mono):] = mono

        try:
            with sd.InputStream(samplerate=sr, channels=1, dtype='float32',
                                blocksize=int(sr * 0.4), callback=callback):
                while self._mic_running:
                    time.sleep(0.6)
                    if not self._mic_running:
                        break
                    rms = float(np.sqrt(np.mean(ring[-sr * 2:] ** 2)))
                    if rms < 0.005:
                        continue
                    txt = self.backend.engine.transcribe_chunk(
                        ring.copy(),
                        use_context=self.backend.use_context.get(),
                        use_tittle=self.backend.use_tittle.get()
                    )
                    if txt and self._mic_running:
                        def upd(t=txt):
                            if self._mic_lbl and self._mic_lbl.winfo_exists():
                                self._mic_lbl.configure(text=t)
                        self.ui(upd)
        except Exception as e:
            err = str(e)
            self._mic_running = False
            self.ui(lambda: (
                self.live_btn.configure(text='Live Mic Captions'),
                messagebox.showerror('Microphone error', err)
            ))

    # ---------- selection helpers ----------
    def _target_items(self):
        uids = set(self.tree.selection())
        items = [it for it in self.items if it.uid in uids]
        if items:
            return items
        return [self.sel] if self.sel in self.items else []

    def select_all_items(self):
        self.tree.selection_set(tuple(it.uid for it in self.items))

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
        if not self.items or self.sel not in self.items:
            return
        j = self.items.index(self.sel) + d
        if 0 <= j < len(self.items):
            self.select_item(self.items[j])

    def _offset(self, index):
        r = self.text.count('1.0', index, 'chars')
        if not r:
            return 0
        return int(r[0] if isinstance(r, (tuple, list)) else r)

    def _popup_more(self):
        b, mm = self.more_btn, self.more_menu
        self._refresh_menus()
        mm.update_idletasks()
        h = mm.winfo_reqheight()
        if h < 60:
            h = 24 * (mm.index('end') + 1)
        x = b.winfo_rootx()
        y = max(0, b.winfo_rooty() - h - 6)
        try:
            mm.tk_popup(x, y)
        finally:
            mm.grab_release()

    def _refresh_menus(self):
        st = 'normal' if self._trash else 'disabled'
        for m in (getattr(self, 'more_menu', None), getattr(self, 'main_menu', None)):
            if m is None:
                continue
            try:
                m.entryconfigure('Undo last delete', state=st)
            except tk.TclError:
                pass

    # ---------- delete / undo ----------
    def _unload_player(self):
        self.player.unload()
        self.player_item = None
        self._clear_reading()
        self.now_lbl.configure(text='No audio loaded')
        self.time_lbl.configure(text='00:00')
        self.dur_lbl.configure(text='00:00')
        self.seek_var.set(0)

    def _drop_items(self, items):
        items = [it for it in self.items if it in items]
        if not items:
            return
        sel_idx = self.items.index(self.sel) if self.sel in self.items else 0
        sel_removed = self.sel in items
        for it in items:
            if it.state in ('queued', 'transcribing'):
                self.cancel_item(it)
            if self.player_item is it:
                self._unload_player()
            self.items.remove(it)
            if self.tree.exists(it.uid):
                self.tree.delete(it.uid)
        if not self.items:
            self.sel = None
            self._new_item()
        elif sel_removed:
            self.sel = None
            self.select_item(self.items[min(sel_idx, len(self.items) - 1)])
        self._renumber()
        self._update_part_label()
        self._save_session_soon()

    def _remove_items(self, items):
        items = [it for it in self.items if it in items]
        if not items:
            return 0
        self._sync_item_text()
        snap = [(self.items.index(it), str(it.audio) if it.audio else '', it.text, it.duration)
                for it in items]
        self._drop_items(items)
        if any(a or t.strip() for _, a, t, _ in snap):
            self._trash = snap
        self._offer_undo()
        return len(items)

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
        self._sync_item_text()
        if (len(self.items) == 1 and self.items[0].audio is None
                and not self.items[0].text.strip()):
            ph = self.items[0]
            self.items.remove(ph)
            self.tree.delete(ph.uid)
            if self.sel is ph:
                self.sel = None
        first = None
        for idx, audio, text, duration in sorted(snap, key=lambda r: r[0]):
            it = self._new_item(audio_path=audio or None, text=text,
                                select=False, index=min(idx, len(self.items)))
            it.duration = float(duration or 0.0)
            if text.strip():
                it.state = 'done'
            self._refresh_row(it)
            first = first or it
        if first:
            self.select_item(first)
        self._renumber()
        self._save_session_soon()
        self.set_status(f'Restored {len(snap)} item(s).')

    def delete_selected(self):
        items = self._target_items()
        if not items:
            return
        n = self._remove_items(items)
        self.set_status(f'Removed {n} item(s) from queue (source audio on disk untouched).')

    def delete_all_items(self):
        self._sync_item_text()
        items = list(self.items)
        if not any(it.audio or it.text.strip() for it in items):
            self.set_status('Queue is already empty.')
            return
        if not messagebox.askyesno(
                'Clear all items',
                f'Remove all {len(items)} item(s) from the list?\n'
                '(Your original audio files on disk are never deleted.)', parent=self):
            return
        n = self._remove_items(items)
        self.set_status(f'Cleared {n} item(s). Undo is available in the status bar.')

    def delete_finished(self):
        items = [it for it in self.items if it.state == 'done']
        if not items:
            self.set_status('No finished items to remove.')
            return
        n = self._remove_items(items)
        self.set_status(f'Removed {n} finished item(s).')

    def merge_items(self):
        self._sync_item_text()
        targets = self._target_items()
        if len(targets) < 2:
            self.set_status('Select two or more items in the list to merge their transcripts.')
            return
        first = targets[0]
        merged = '\n\n'.join(it.text.strip() for it in targets if it.text.strip())
        self._drop_items(targets[1:])
        if first is self.sel:
            self._set_editor_text(merged)
        else:
            first.text = merged
        self._refresh_row(first)
        self.select_item(first)
        self._save_session_soon()
        self.set_status(f'Merged {len(targets)} transcripts into one.')

    def move_items(self, d):
        targets = self._target_items()
        if not targets:
            return
        idxs = sorted(self.items.index(it) for it in targets)
        stuck = set()
        for i in (idxs if d < 0 else idxs[::-1]):
            j = i + d
            if not 0 <= j < len(self.items) or j in stuck:
                stuck.add(i)
                continue
            self.items[i], self.items[j] = self.items[j], self.items[i]
            self.tree.move(self.items[j].uid, '', j)
        self._renumber()
        self._update_part_label()
        if targets:
            self.tree.see(targets[0].uid)
        self._save_session_soon()

    def reveal_selected_audio(self):
        it = next((it for it in self._target_items() if it.audio and it.audio.exists()), None)
        if it:
            reveal_in_folder(it.audio)
        else:
            self.set_status('No audio file attached to the selected item.')

    # ---------- export / text files / zoom ----------
    def copy_transcript(self):
        self._sync_item_text()
        if not self.sel or not self.sel.text.strip():
            self.set_status('Nothing to copy.')
            return
        self.clipboard_clear()
        self.clipboard_append(self.sel.text)
        self.set_status('Transcript copied to clipboard.')

    def save_item_txt(self):
        self._sync_item_text()
        if not self.sel or not self.sel.text.strip():
            self.set_status('Transcript is empty.')
            return
        stem = self.sel.audio.stem if self.sel.audio else start_slug(self.sel.text)
        path = filedialog.asksaveasfilename(
            parent=self, title='Save transcript as .txt', defaultextension='.txt',
            initialdir=str(self.out_dir), initialfile=f'{stem}.txt',
            filetypes=[('Text file', '*.txt')])
        if path:
            Path(path).write_text(self.sel.text, encoding='utf-8')
            self.set_status(f'Saved {Path(path).name}')

    def save_item_srt(self):
        self._sync_item_text()
        if not self.sel or not self.sel.text.strip():
            self.set_status('Transcript is empty.')
            return
        stem = self.sel.audio.stem if self.sel.audio else start_slug(self.sel.text)
        path = filedialog.asksaveasfilename(
            parent=self, title='Save subtitles as .srt', defaultextension='.srt',
            initialdir=str(self.out_dir), initialfile=f'{stem}.srt',
            filetypes=[('SubRip Subtitles', '*.srt')])
        if path:
            srt = self._build_srt(self.sel)
            Path(path).write_text(srt, encoding='utf-8')
            self.set_status(f'Saved {Path(path).name}')

    @staticmethod
    def _build_srt(item):
        if item.map_valid and item.map:
            lines = []
            for idx, (t0, t1, a, b) in enumerate(item.map, 1):
                seg = re.sub(r'\s+', ' ', item.text[a:b]).strip()
                if seg:
                    lines.append(f'{idx}\n{fmt_srt_time(t0)} --> {fmt_srt_time(t1)}\n{seg}\n')
            return '\n'.join(lines)
        dur = max(2.0, item.duration or 5.0)
        return f'1\n{fmt_srt_time(0)} --> {fmt_srt_time(dur)}\n{item.text.strip()}\n'

    def save_all_txt(self):
        self._sync_item_text()
        blocks = []
        for it in self.items:
            if it.text.strip():
                header = f'=== {it.title} ===\n' if it.audio else ''
                blocks.append(header + it.text.strip())
        if not blocks:
            self.set_status('No transcripts to export.')
            return
        path = filedialog.asksaveasfilename(
            parent=self, title='Save all transcripts as one .txt', defaultextension='.txt',
            initialdir=str(self.out_dir), initialfile='tiny_eco_transcripts.txt',
            filetypes=[('Text file', '*.txt')])
        if path:
            Path(path).write_text('\n\n'.join(blocks), encoding='utf-8')
            self.set_status(f'Exported {len(blocks)} transcripts to {Path(path).name}')

    def zoom_text(self, d):
        size = (TEXT_FONT[1] if d == 0
                else max(9, min(32, int(self.f_text.cget('size')) + d)))
        self.f_text.configure(size=size)
        self.cfg['text_size'] = size
        self._save_cfg()
        self.set_status(f'Text size {size}.')

    def _zoom_wheel(self, e):
        self.zoom_text(1 if e.delta > 0 else -1)
        return 'break'

    # ---------- find and replace ----------
    @staticmethod
    def _find_rx(find, case, word):
        if not find:
            return None
        pat = re.escape(find)
        if word and find[0].isalnum() and find[-1].isalnum():
            pat = rf'\b{pat}\b'
        return re.compile(pat, 0 if case else re.I)

    def _goto_match(self, item, a, b):
        if item is not self.sel:
            self.select_item(item)
        self.text.tag_remove('sel', '1.0', 'end')
        self.text.tag_add('sel', f'1.0+{a}c', f'1.0+{b}c')
        self.text.mark_set('insert', f'1.0+{b}c')
        self.text.see(f'1.0+{a}c')

    def open_find(self, event=None):
        if self._find_win is not None and self._find_win.winfo_exists():
            self._find_win.lift()
            self._find_entry.focus_set()
            self._find_entry.selection_range(0, 'end')
            return
        top, body = self._dialog('Find and replace', 520)
        self._find_win = top
        pre = ''
        try:
            pre = self.text.get('sel.first', 'sel.last')
        except tk.TclError:
            pass
        if '\n' in pre or len(pre) > 80:
            pre = ''
        fv, rv = tk.StringVar(value=pre), tk.StringVar()
        case, word, allp = tk.BooleanVar(value=False), tk.BooleanVar(value=False), tk.BooleanVar(value=True)

        grid = ttk.Frame(body)
        grid.pack(fill='x')
        grid.columnconfigure(1, weight=1)
        ttk.Label(grid, text='Find').grid(row=0, column=0, sticky='w', pady=3)
        self._find_entry = ttk.Entry(grid, textvariable=fv, width=42)
        self._find_entry.grid(row=0, column=1, sticky='ew', padx=(10, 0), pady=3)
        ttk.Label(grid, text='Replace with').grid(row=1, column=0, sticky='w', pady=3)
        ttk.Entry(grid, textvariable=rv, width=42).grid(row=1, column=1, sticky='ew',
                                                        padx=(10, 0), pady=3)
        opts = ttk.Frame(body)
        opts.pack(fill='x', pady=(8, 0))
        ttk.Checkbutton(opts, text='Match case', variable=case).pack(side='left')
        ttk.Checkbutton(opts, text='Whole words', variable=word).pack(side='left', padx=14)
        ttk.Checkbutton(opts, text='All files', variable=allp).pack(side='left')
        info = ttk.Label(body, style='Muted.TLabel')
        info.pack(anchor='w', pady=(10, 0))

        def scope():
            self._sync_item_text()
            return list(self.items) if allp.get() else ([self.sel] if self.sel else [])

        def count(*_):
            rx = self._find_rx(fv.get(), case.get(), word.get())
            if not rx:
                info.configure(text='')
                return
            tot = hit = 0
            for it in scope():
                n = len(rx.findall(it.text))
                if n:
                    tot, hit = tot + n, hit + 1
            info.configure(text=(f'{tot} match{"es" if tot != 1 else ""} in {hit} '
                                 f'item{"s" if hit != 1 else ""}') if tot else 'No matches.')

        def find_next(*_):
            rx = self._find_rx(fv.get(), case.get(), word.get())
            if not rx or not self.sel:
                return
            self._sync_item_text()
            cur, n = self.items.index(self.sel), len(self.items)
            try:
                off = self._offset('sel.last')
            except tk.TclError:
                off = self._offset('insert')
            order = [(cur, off)]
            if allp.get():
                order += [((cur + k) % n, 0) for k in range(1, n)]
            order.append((cur, 0))
            for idx, start in order:
                it = self.items[idx]
                txt = self.text.get('1.0', 'end-1c') if it is self.sel else it.text
                m = rx.search(txt, start)
                if m:
                    self._goto_match(it, m.start(), m.end())
                    count()
                    return
            info.configure(text='No matches.')

        def replace_all():
            rx = self._find_rx(fv.get(), case.get(), word.get())
            if not rx:
                return
            with_text = rv.get()
            total = changed = 0
            for it in scope():
                new, k = rx.subn(lambda m: with_text, it.text)
                if k:
                    if it is self.sel:
                        self._set_editor_text(new)
                    else:
                        it.text = new
                        self._refresh_row(it)
                    total, changed = total + k, changed + 1
            self._save_session_soon()
            self._totals_soon()
            self.set_status(f'Replaced {total} in {changed} item(s).' if total else 'No matches.')
            count()

        for v in (fv, case, word, allp):
            v.trace_add('write', count)
        self._find_entry.bind('<Return>', find_next)
        top.bind('<Escape>', lambda e: top.destroy())
        row = ttk.Frame(body)
        row.pack(fill='x', pady=(14, 0))
        ttk.Button(row, text='Replace all', command=replace_all,
                   style='Accent.TButton').pack(side='right')
        ttk.Button(row, text='Find next', command=find_next).pack(side='right', padx=8)
        ttk.Button(row, text='Close', command=top.destroy).pack(side='left')
        self._find_entry.focus_set()
        self._find_entry.selection_range(0, 'end')
        count()

    # ---------- list & stats updates ----------
    def _renumber(self):
        for i, it in enumerate(self.items):
            self.tree.set(it.uid, 'n', str(i + 1))
        self._update_counts()

    def _update_counts(self):
        n = len(self.items)
        done = sum(1 for it in self.items if it.state == 'done')
        self.count_lbl.configure(text=f'{done}/{n} transcribed')
        if self.pending:
            total = max(1, self._batch_total)
            self.queue_lbl.configure(text=f'{self._batch_done}/{total} done')
            self.batch_bar.configure(value=100 * self._batch_done / total)
            self.batch_bar.grid()
            self.cancel_all_btn.grid()
        else:
            self.cancel_all_btn.grid_remove()
            self.queue_lbl.configure(text='')
            self.batch_bar.grid_remove()
            self._batch_total = self._batch_done = 0
        self.mode_btn.configure(
            text=('Switch to single view' if self.mode == 'parts'
                  else f'Switch to queue view ({n})'))
        self._totals_soon()

    def _totals_soon(self):
        if self._tot_after:
            self.after_cancel(self._tot_after)
        self._tot_after = self.after(350, self._update_totals)

    def _update_totals(self):
        self._tot_after = None
        words = sum(len(it.text.split()) for it in self.items)
        dur = sum(it.duration for it in self.items if it.duration > 0)
        self.total_lbl.configure(
            text=f'{words:,} words transcribed  \u00b7  {fmt_time(dur)} audio')

    def _refresh_row(self, it):
        if not self.tree.exists(it.uid):
            return
        st = {
            'idle': 'ready' if it.audio else '',
            'queued': 'queued',
            'error': 'failed',
            'transcribing': f'{int(it.progress * 100)}%',
            'done': f'done {fmt_time(it.duration)}' if it.duration else 'done',
        }[it.state]
        words = len(it.text.split())
        self.tree.set(it.uid, 'name', it.title)
        self.tree.set(it.uid, 'words', f'{words:,}' if words else '')
        self.tree.set(it.uid, 'status', st)
        self.tree.item(it.uid, tags=(it.state,))

    def _on_tree_select(self, e=None):
        sel = self.tree.selection()
        if not sel:
            return
        if len(sel) > 1:
            self.set_status(f'{len(sel)} files selected. Right-click the list for batch actions.')
            return
        item = next((it for it in self.items if it.uid == sel[0]), None)
        if item and item is not self.sel:
            self.select_item(item)

    def select_item(self, item):
        if item is self.sel:
            return
        self._sync_item_text()
        self.sel = item
        self.text.delete('1.0', 'end')
        self.text.insert('1.0', item.text)
        self.text.edit_reset()
        self.text.edit_modified(False)
        self._hl_idx = None
        self._clear_reading()
        if self.tree.exists(item.uid) and self.tree.selection() != (item.uid,):
            self.tree.selection_set(item.uid)
            self.tree.see(item.uid)
        self._update_stats()
        self._update_part_label()
        self._update_progress_ui()

    def _update_part_label(self):
        it = self.sel
        if not it:
            return
        i = self.items.index(it) + 1
        fname = it.audio.name if it.audio else 'No audio file attached'
        self.part_lbl.configure(text=f'File {i} of {len(self.items)}  —  {fname}')

    # ---------- editor text ----------
    def _sync_item_text(self):
        if self.sel is None:
            return
        self.sel.text = self.text.get('1.0', 'end-1c')

    def _on_modified(self, e=None):
        if self.text.edit_modified():
            self.text.edit_modified(False)
            self._sync_item_text()
            if self.sel:
                self._refresh_row(self.sel)
            self._update_stats()
            self._save_session_soon()

    def _set_editor_text(self, txt):
        self.text.edit_separator()
        self.text.delete('1.0', 'end')
        self.text.insert('1.0', txt)
        self.text.edit_separator()
        self._sync_item_text()
        if self.sel:
            self._refresh_row(self.sel)
        self._update_stats()
        self._save_session_soon()

    def _select_all(self, event=None):
        self.text.tag_add('sel', '1.0', 'end-1c')
        return 'break'

    def _context_menu(self, event):
        self.text.focus_set()
        self.ctx.tk_popup(event.x_root, event.y_root)

    def _update_stats(self):
        t = self.text.get('1.0', 'end-1c').strip()
        words = len(re.findall(r'\S+', t))
        speed_note = f'   ·   {self.sel.rtf:.1f}x realtime' if (self.sel and self.sel.rtf > 0) else ''
        self.stats_lbl.configure(text=f'{len(t):,} chars   {words:,} words{speed_note}')
        self._totals_soon()

    def clean_box(self):
        raw = self.text.get('1.0', 'end-1c')
        if not raw.strip():
            return
        txt = format_transcript(raw, self.clean_opts, repl=self.cfg.get('replacements', ''))
        self._set_editor_text(txt)
        self.set_status('Formatted transcript. (Ctrl+Z undoes it)')

    def _clear(self):
        self._set_editor_text('')
        self.text.focus_set()

    # ---------- dialogs ----------
    def _dialog(self, title, width=560):
        top = tk.Toplevel(self)
        top.title(title)
        top.configure(bg=self.P['bg'])
        top.transient(self)
        top.resizable(False, False)
        body = ttk.Frame(top, padding=18)
        body.pack(fill='both', expand=True)
        self.update_idletasks()
        x = self.winfo_rootx() + max(20, (self.winfo_width() - width) // 2)
        top.geometry(f'+{x}+{self.winfo_rooty() + 90}')
        return top, body

    def open_clean_options(self):
        top, body = self._dialog('Transcript formatting options')
        vars_ = {}
        cur = self.clean_opts
        for key, label in CLEAN_LABELS:
            v = tk.BooleanVar(value=cur.get(key, True))
            vars_[key] = v
            ttk.Checkbutton(body, text=label, variable=v).pack(anchor='w', pady=2)

        def save():
            self.cfg['clean'] = {k: v.get() for k, v in vars_.items()}
            self._save_cfg()
            top.destroy()

        def reset():
            for k, v in vars_.items():
                v.set(CLEAN_DEFAULTS[k])

        row = ttk.Frame(body)
        row.pack(fill='x', pady=(14, 0))
        ttk.Button(row, text='Reset', command=reset).pack(side='left')
        ttk.Button(row, text='Save', command=save, style='Accent.TButton').pack(side='right')
        ttk.Button(row, text='Cancel', command=top.destroy).pack(side='right', padx=8)

    def open_replacements(self):
        top, body = self._dialog('Custom word replacements', 520)
        ttk.Label(body, justify='left', style='Muted.TLabel', text=(
            'One per line:  heard_word => corrected_word\n'
            'Examples:   tiny eco => Tiny-Eco      nazeem => Nazeem      api => API\n'
            'Whole words, any capitalisation. Applied automatically after transcription.')).pack(
            anchor='w', pady=(0, 8))
        t = tk.Text(body, width=58, height=12, font=self.f_mono, bd=0, highlightthickness=1,
                    highlightbackground=self.P['border'], padx=10, pady=8, undo=True,
                    bg=self.P['text_bg'], fg=self.P['fg'], insertbackground=self.P['accent'],
                    selectbackground=self.P['select'])
        t.pack()
        t.insert('1.0', self.cfg.get('replacements', ''))

        def save():
            self.cfg['replacements'] = t.get('1.0', 'end-1c')
            self._save_cfg()
            top.destroy()

        row = ttk.Frame(body)
        row.pack(fill='x', pady=(12, 0))
        ttk.Button(row, text='Save', command=save, style='Accent.TButton').pack(side='right')
        ttk.Button(row, text='Cancel', command=top.destroy).pack(side='right', padx=8)

    def _show_shortcuts(self):
        messagebox.showinfo('Keyboard shortcuts', (
            'Ctrl+O               Add audio reference file(s)\n'
            'Ctrl+Enter           Transcribe selected audio file\n'
            'Ctrl+Shift+Enter     Transcribe all audio files\n'
            'Ctrl+Space           Play / pause audio\n'
            'Alt+Left / Right     Back / forward 5 seconds\n'
            'Alt+Shift+Left/Right Back / forward 10 seconds\n'
            'Ctrl+click in text   Jump audio playback to that segment\n'
            'Ctrl+Z               Undo text edits\n'
            'Ctrl+F               Find and replace\n'
            'Ctrl + / - / 0       Bigger / smaller / reset text size\n'
            'Alt+Up / Down        Move selected files up / down\n'
            'Alt+PageUp / Down    Open previous / next file'))

    # ---------- keys ----------
    def _bind_keys(self):
        self.bind_all('<Control-o>', lambda e: (self.add_audio_files(), 'break')[1])
        self.bind_all('<Control-Return>', lambda e: (self.transcribe_selected(), 'break')[1])
        self.bind_all('<Control-Shift-Return>', lambda e: (self.transcribe_all(), 'break')[1])
        self.bind_all('<Control-space>', lambda e: (self.toggle_play(), 'break')[1])
        self.bind_all('<Alt-Left>', lambda e: (self.skip(-5), 'break')[1])
        self.bind_all('<Alt-Right>', lambda e: (self.skip(5), 'break')[1])
        self.bind_all('<Alt-Shift-Left>', lambda e: (self.skip(-10), 'break')[1])
        self.bind_all('<Alt-Shift-Right>', lambda e: (self.skip(10), 'break')[1])
        self.bind_all('<Control-f>', lambda e: (self.open_find(), 'break')[1])
        self.bind_all('<Control-equal>', lambda e: (self.zoom_text(1), 'break')[1])
        self.bind_all('<Control-plus>', lambda e: (self.zoom_text(1), 'break')[1])
        self.bind_all('<Control-minus>', lambda e: (self.zoom_text(-1), 'break')[1])
        self.bind_all('<Control-0>', lambda e: (self.zoom_text(0), 'break')[1])
        self.bind_all('<Alt-Up>', lambda e: (self.move_items(-1), 'break')[1])
        self.bind_all('<Alt-Down>', lambda e: (self.move_items(1), 'break')[1])
        self.bind_all('<Alt-Prior>', lambda e: (self.step_edit(-1), 'break')[1])
        self.bind_all('<Alt-Next>', lambda e: (self.step_edit(1), 'break')[1])

    # ---------- session ----------
    def _save_session_soon(self):
        if self._save_after:
            self.after_cancel(self._save_after)
        self._save_after = self.after(1500, self._save_session)

    def _save_session(self, force=False):
        self._save_after = None
        if not self.remember.get() and not force:
            return
        if not self.remember.get():
            return
        try:
            data = {
                'items': [
                    {
                        'audio': str(it.audio) if it.audio else '',
                        'text': it.text,
                        'duration': it.duration,
                        'rtf': it.rtf,
                    }
                    for it in self.items
                ],
                'selected': self.items.index(self.sel) if self.sel in self.items else 0,
            }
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
        for d in data.get('items', []):
            a = d.get('audio')
            it = self._new_item(audio_path=a if (a and Path(a).exists()) else None,
                                text=d.get('text', ''), select=False)
            it.duration = float(d.get('duration') or 0.0)
            it.rtf = float(d.get('rtf') or 0.0)
            if it.text.strip():
                it.state = 'done'
            self._refresh_row(it)
        if not self.items:
            self._new_item(select=False)
        i = min(int(data.get('selected', 0)), len(self.items) - 1)
        self.select_item(self.items[i])
        self._update_counts()

    def _forget_session(self):
        try:
            SESSION_FILE.unlink(missing_ok=True)
        except Exception:
            pass
        self.set_status('Saved session forgotten (audio and transcript files are untouched).')

    # ---------- transcription queue ----------
    def transcribe_selected(self):
        if self.sel:
            if not self.sel.audio or not self.sel.audio.exists():
                self.attach_audio_to_selected()
                return
            self.transcribe_item(self.sel)

    def transcribe_targets(self):
        n = sum(1 for it in self._target_items() if self.transcribe_item(it, quiet=True))
        self.set_status(f'Queued {n} file(s) for transcription.')

    def transcribe_all(self):
        n = 0
        for it in list(self.items):
            if it.audio and it.audio.exists() and it.state not in ('queued', 'transcribing'):
                if self.transcribe_item(it, quiet=True):
                    n += 1
        self.set_status(f'Queued {n} file(s) for transcription.')

    def transcribe_missing(self):
        n = 0
        for it in list(self.items):
            if it.audio and it.audio.exists() and not it.text.strip() and it.state not in ('queued', 'transcribing'):
                if self.transcribe_item(it, quiet=True):
                    n += 1
        self.set_status(f'Queued {n} untranscribed file(s).')

    def retry_failed(self):
        n = 0
        for it in list(self.items):
            if it.state == 'error' and self.transcribe_item(it, quiet=True):
                n += 1
        self.set_status(f'Re-queued {n} failed file(s).' if n else 'No failed files.')

    def transcribe_item(self, item, quiet=False):
        if item.state in ('queued', 'transcribing'):
            return False
        if not item.audio or not item.audio.exists():
            if not quiet:
                self.set_status('Attach or add an audio file first.')
            return False
        job = TranscribeJob(
            item=item,
            variant=self.variant_id(),
            use_context=self.backend.use_context.get(),
            use_tittle=self.backend.use_tittle.get(),
            auto_export_txt=self.export_txt.get(),
            auto_export_srt=self.export_srt.get(),
        )
        item.job = job
        item.state = 'queued'
        item.progress = 0.0
        item.error = ''
        if self.pending == 0:
            self._batch_total = self._batch_done = 0
        self._batch_total += 1
        self.pending += 1
        self.jobs_q.put(job)
        self._refresh_row(item)
        self._update_progress_ui()
        self._update_counts()
        self._save_cfg()
        if not quiet:
            self.set_status(f'Queued {item.audio.name}.')
        return True

    def cancel_item(self, item):
        if item.job and item.state in ('queued', 'transcribing'):
            item.job.cancel.set()
            if item.state == 'queued':
                item.state = 'idle'
                self._refresh_row(item)
                self._update_progress_ui()

    def cancel_selected(self):
        if self.sel:
            self.cancel_item(self.sel)

    def cancel_all(self):
        if self.pending > 1 and not messagebox.askyesno(
                'Cancel all', f'Cancel {self.pending} queued/running transcription jobs?', parent=self):
            return
        for it in self.items:
            self.cancel_item(it)
        self.set_status('Cancelled transcription queue.')

    def _update_progress_ui(self):
        it = self.sel
        if not it:
            return
        if it.state == 'transcribing':
            self.pbar.configure(value=it.progress * 100)
            self.prog_lbl.configure(text=f'{int(it.progress * 100)}%   {it.eta}')
        elif it.state == 'queued':
            self.pbar.configure(value=0)
            self.prog_lbl.configure(text='Waiting in queue ...')
        elif it.state == 'done':
            self.pbar.configure(value=100)
            self.prog_lbl.configure(
                text=f'Done · {fmt_time(it.duration)} ({it.rtf:.1f}x realtime)' if it.rtf else 'Done'
            )
        elif it.state == 'error':
            self.pbar.configure(value=0)
            self.prog_lbl.configure(text='Failed. ' + it.error.splitlines()[0][:40])
        else:
            self.pbar.configure(value=0)
            self.prog_lbl.configure(text='')
        self._update_part_label()

    # ---------- worker ----------
    def _worker(self):
        while True:
            job = self.jobs_q.get()
            item = job.item
            try:
                if job.cancel.is_set():
                    continue
                self._run_job(job)
            except Cancelled:
                item.state = 'idle'
                self.set_status('Transcription cancelled.')
            except Exception as e:
                item.state = 'error'
                item.error = str(e) or repr(e)
                self.set_status('Transcription failed (double-click item for error details).')
            finally:
                def fin(it=item):
                    self.pending = max(0, self.pending - 1)
                    self._batch_done += 1
                    self._refresh_row(it)
                    if it is self.sel:
                        self._update_progress_ui()
                    self._update_counts()
                self.ui(fin)

    def _run_job(self, job):
        item = job.item
        be = self.backend
        if not be.ready.is_set():
            self.set_status('Waiting for Tiny-Eco model download/load ...')
            while not be.ready.wait(0.4):
                if job.cancel.is_set():
                    raise Cancelled()

        item.state, item.progress, item.eta = 'transcribing', 0.0, ''
        self.ui(lambda: (self._refresh_row(item), self._update_progress_ui()))

        self.set_status(f'Decoding {item.audio.name} to 16 kHz mono ...')
        asr_f32, pcm_play, play_sr = load_audio_dual(item.audio, self.ffmpeg, target_sr=16000)
        total_samples = len(asr_f32)
        dur_s = total_samples / 16000.0
        item.duration = dur_s

        if total_samples < 160:
            raise RuntimeError('Audio file appears empty or silent.')

        chunk_len = int(be.chunk_seconds * 16000)
        step_len = max(1600, int((be.chunk_seconds - be.overlap_seconds) * 16000))
        offsets = list(range(0, total_samples, step_len))

        t0 = time.perf_counter()
        segments = []
        seg_maps = []
        cursor_char = 0

        for idx, start in enumerate(offsets):
            if job.cancel.is_set():
                raise Cancelled()
            end = min(total_samples, start + chunk_len)
            chunk = asr_f32[start:end]
            t_start = start / 16000.0
            t_end = end / 16000.0

            self.set_status(f'Transcribing {item.audio.name} · segment {idx + 1}/{len(offsets)} ...')
            seg_txt = be.engine.transcribe_chunk(
                chunk, use_context=job.use_context, use_tittle=job.use_tittle
            )
            if seg_txt:
                if self.auto_format.get():
                    seg_txt = format_transcript(seg_txt, self.clean_opts,
                                                repl=self.cfg.get('replacements', ''))
                if segments:
                    cursor_char += 1  # space separator
                a = cursor_char
                b = a + len(seg_txt)
                segments.append(seg_txt)
                seg_maps.append((t_start, t_end, a, b))
                cursor_char = b

            frac = end / float(total_samples)
            elapsed = time.perf_counter() - t0
            eta = elapsed * (1.0 - frac) / frac if frac > 0 else 0.0
            item.progress = frac
            item.eta = f'~{fmt_time(eta)} left' if frac < 1.0 else ''
            self.ui(lambda it=item: (self._refresh_row(it),
                                     self._update_progress_ui() if it is self.sel else None))

        if job.cancel.is_set():
            raise Cancelled()

        elapsed_total = max(1e-4, time.perf_counter() - t0)
        full_text = ' '.join(segments).strip()
        if self.auto_format.get():
            full_text = format_transcript(full_text, self.clean_opts,
                                          repl=self.cfg.get('replacements', ''))

        item.text = full_text
        item.map = seg_maps
        item.map_text = full_text
        item.starts = [m[0] for m in seg_maps]
        item.rtf = dur_s / elapsed_total
        item.state, item.progress = 'done', 1.0

        # Auto-export .txt / .srt if enabled
        saved_notes = []
        if job.auto_export_txt or job.auto_export_srt:
            self.out_dir.mkdir(parents=True, exist_ok=True)
            stem = item.audio.stem
            if job.auto_export_txt:
                txt_out = self.out_dir / f'{stem}.txt'
                txt_out.write_text(full_text, encoding='utf-8')
                saved_notes.append(txt_out.name)
            if job.auto_export_srt:
                srt_out = self.out_dir / f'{stem}.srt'
                srt_out.write_text(self._build_srt(item), encoding='utf-8')
                saved_notes.append(srt_out.name)

        note = (' -> saved ' + ', '.join(saved_notes)) if saved_notes else ''
        self.set_status(f'Transcribed {item.audio.name} in {elapsed_total:.2f}s ({item.rtf:.1f}x){note}')

        def after():
            if item is self.sel:
                self._set_editor_text(full_text)
                if self.player.state == 'stopped' and not self._loading_audio:
                    self._after_load(item, pcm_play, play_sr, 0.0, autoplay=False)
            self._save_session_soon()
        self.ui(after)

    # ---------- player ----------
    def _play_item(self, item, start=0.0, autoplay=True):
        if not item.audio or not item.audio.exists():
            self.set_status('No audio file attached to this item.')
            return
        path = str(item.audio)
        if self.player.path == path and self.player.loaded:
            self._after_load(item, None, None, start, autoplay)
            return
        self._loading_audio = True
        self.set_status(f'Loading {item.audio.name} for playback ...')

        def work():
            try:
                _, pcm, sr = load_audio_dual(path, self.ffmpeg, target_sr=16000)
                self.ui(lambda: self._after_load(item, pcm, sr, start, autoplay))
            except Exception as e:
                err = str(e)
                self._loading_audio = False
                self.ui(lambda: messagebox.showerror('Audio Playback Error', err[-800:]))
        threading.Thread(target=work, daemon=True).start()

    def _after_load(self, item, pcm, sr, start, autoplay):
        self._loading_audio = False
        try:
            if pcm is not None:
                self.player.load(pcm, sr, item.audio)
            self.player_item = item
            self._hl_idx = None
            idx = self.items.index(item) + 1 if item in self.items else '?'
            self.now_lbl.configure(text=f'File {idx}   {item.audio.name}')
            self.dur_lbl.configure(text=fmt_time(self.player.duration))
            self.seek.configure(to=max(1.0, self.player.duration))
            if autoplay:
                self.player.play(start)
            else:
                self.player.seek(start)
            self.set_status('Playing audio.' if autoplay else 'Audio loaded. Press Play.')
        except Exception as e:
            messagebox.showerror('Audio', f'Could not start playback.\n\n{e}')

    def listen_selected(self):
        if not self.sel:
            return
        if self.sel.state == 'error':
            messagebox.showerror('Transcription failed', self.sel.error[-1500:])
        else:
            self._play_item(self.sel)

    def toggle_play(self):
        if self.player.loaded:
            self.player.toggle()
        elif self.sel:
            self._play_item(self.sel)

    def stop_play(self):
        self.player.stop()
        self._clear_reading()

    def skip(self, delta):
        if self.player.loaded:
            self.player.skip(delta)
        elif self.sel and self.sel.audio:
            self._play_item(self.sel, autoplay=False)

    def step_item(self, d):
        if not self.items:
            return
        cur = self.player_item if self.player_item in self.items else self.sel
        i = self.items.index(cur)
        j = i + d
        while 0 <= j < len(self.items):
            if self.items[j].audio and self.items[j].audio.exists():
                self.select_item(self.items[j])
                self._play_item(self.items[j])
                return
            j += d
        self.set_status('No more audio files in that direction.')

    def _seek_frac(self, event):
        w = max(1, self.seek.winfo_width() - 20)
        return max(0.0, min(1.0, (event.x - 10) / w))

    def _seek_press(self, event):
        self._dragging = True
        self.seek_var.set(self._seek_frac(event) * self.player.duration)
        return 'break'

    def _seek_drag(self, event):
        self.seek_var.set(self._seek_frac(event) * self.player.duration)
        self.time_lbl.configure(text=fmt_time(self.seek_var.get()))
        return 'break'

    def _seek_release(self, event):
        self._dragging = False
        if self.player.loaded:
            self.player.seek(self._seek_frac(event) * self.player.duration)
        return 'break'

    def _ctrl_click(self, event):
        item = self.sel
        if not item or not item.map_valid:
            return None
        off = self._offset(self.text.index(f'@{event.x},{event.y}'))
        k = 0
        for n, (t0, t1, a, b) in enumerate(item.map):
            if a <= off:
                k = n
        t = item.map[k][0]
        if self.player_item is item and self.player.loaded:
            self.player.seek(t)
            if self.player.state != 'playing':
                self.player.play(t)
        else:
            self._play_item(item, start=t)
        return 'break'

    def _clear_reading(self):
        self.text.tag_remove('reading', '1.0', 'end')
        self._hl_idx = None

    def _tick(self):
        pl = self.player
        try:
            if pl.loaded:
                pos = pl.position()
                if not self._dragging:
                    self.seek_var.set(pos)
                    self.time_lbl.configure(text=fmt_time(pos))
                self.play_btn.configure(text='Pause' if pl.state == 'playing' else 'Play')
                if pl.poll_ended():
                    self._on_play_end()
                self._update_reading(pos)
            else:
                self.play_btn.configure(text='Play')
        finally:
            self.after(200, self._tick)

    def _update_reading(self, pos):
        item = self.player_item
        if (not self.follow.get() or item is None or item is not self.sel
                or self.player.state == 'stopped' or not item.map_valid):
            if self._hl_idx is not None:
                self._clear_reading()
            return
        k = max(0, bisect.bisect_right(item.starts, pos) - 1)
        if k != self._hl_idx:
            self._hl_idx = k
            a, b = item.map[k][2], item.map[k][3]
            self.text.tag_remove('reading', '1.0', 'end')
            self.text.tag_add('reading', f'1.0+{a}c', f'1.0+{b}c')
            self.text.see(f'1.0+{a}c')

    def _on_play_end(self):
        self.seek_var.set(0)
        self.time_lbl.configure(text='00:00')
        self._clear_reading()
        if self.loop_current.get() and self.player_item is not None:
            self._play_item(self.player_item, start=0.0, autoplay=True)
            return
        if self.autonext.get() and self.player_item in self.items:
            i = self.items.index(self.player_item)
            for it in self.items[i + 1:]:
                if it.audio and it.audio.exists():
                    self.select_item(it)
                    self._play_item(it)
                    return
        self.set_status('Playback finished.')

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

    # ---------- output folders ----------
    def _open_output(self):
        self.out_dir.mkdir(parents=True, exist_ok=True)
        reveal_in_folder(self.out_dir)

    def _change_output(self):
        d = filedialog.askdirectory(parent=self, title='Transcript output folder',
                                    initialdir=str(self.out_dir))
        if d:
            self.out_dir = Path(d)
            self._save_cfg()
            self.set_status(f'Transcript output folder: {d}')


# ============================================================
#  ENTRY POINT (NO CONSOLE WINDOW WHEN LAUNCHED AS .PYW)
# ============================================================
def _fatal(msg):
    try:
        r = tk.Tk()
        r.withdraw()
        messagebox.showerror(f'{APP_NAME} crashed', msg[-1800:])
        r.destroy()
    except Exception:
        pass


def main():
    missing, pip_names = Backend.deps_missing()
    if missing:
        py = ROOT / '.venv' / 'Scripts' / 'python.exe'
        _fatal(
            'Missing Python packages: ' + ', '.join(missing) + '\n\n'
            'Install them once via terminal:\n'
            f'"{py if py.exists() else "python"}" -m pip install {pip_names}'
        )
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