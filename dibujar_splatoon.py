#!/usr/bin/env python3
"""
dibujar_splatoon.py
Draw a 320x120 image (1-bit, black ink) in the Splatoon 3 post editor
running on Ryujinx (Windows or Linux/X11).

How it works
  1. Converts the image to a 320x120 perceptual lightness map and dithers it
     to a 1-bit ink/blank mask so colors and grays keep their shading.
     Pure black-and-white images bypass dithering and stay exact.
  2. Finds the white canvas in the screen capture and calibrates the
     mouse -> touch -> pixel mapping.
  3. Draws only what is missing with the small pen, row by row, as horizontal
     runs; erases what is left over with the small eraser.
  4. Captures again, reads the canvas back pixel by pixel and corrects it.
     Repeats until it matches.

Requirements
  - Pillow and numpy (pip install -r requirements.txt). On Windows also mss
    and pywin32; on Linux/X11 also python-xlib and the xdotool program
    (i3-msg optional).
  - Ryujinx maximized (or at least visible and in the foreground) on a
    1920x1080 monitor, with the game in the post editor and the mouse as
    touch (enable_mouse = false in the Ryujinx configuration).
  - Do not move the mouse while drawing: if the script detects movement, it
    stops. Ctrl+C also stops it safely (releases the mouse button).
  - The Linux/X11 backend is ported from dibujar_smm2.py and has not been
    tested on Linux yet.

Quick usage
  python dibujar_splatoon.py my-post.png
  python dibujar_splatoon.py my-post.png --dither atkinson
  python dibujar_splatoon.py my-post.png --preview --save-mask mask_preview.png
  python dibujar_splatoon.py my-post.png --diagnose
  python dibujar_splatoon.py my-post.png --verify-only --save-canvas canvas_readback.png
"""
import argparse
import ctypes
import os
import re
import subprocess
import sys
import time
from collections import deque

import numpy as np
from PIL import Image, ImageFilter

ES_WINDOWS = sys.platform.startswith("win")
ES_LINUX = sys.platform.startswith("linux")

WIN_LIBS_OK = False
if ES_WINDOWS:
    try:
        import mss
        import win32api
        import win32con
        import win32gui
        WIN_LIBS_OK = True
    except ImportError:
        pass


def _safe_print(*a, **kw):
    """print() wrapper tolerant of characters the Windows console cannot encode."""
    try:
        print(*a, **kw)
    except UnicodeEncodeError:
        print(*(str(x).encode("ascii", "replace").decode() for x in a), **kw)


# --------------------------------------------------------------------------------------
# Measured constants (1920x1080 monitor, Ryujinx maximized, Splatoon 3 v12.0.1)
# --------------------------------------------------------------------------------------
LIENZO_W, LIENZO_H = 320, 120

# Reference white canvas inside the screen capture.
REF_LIENZO_X0, REF_LIENZO_Y0 = 310, 290
REF_LIENZO_ANCHO = 1300

# Ink readback grid (screen pixels).
# Each cell (r, c) covers [L + c*SX, L + (c+1)*SX) x [T + r*SY, T + (r+1)*SY).
LECT_L, LECT_SX = 309.983, 4.06402
LECT_T, LECT_SY = 289.816, 4.06246
# Rows 118 and 119 are partly covered by the game's bottom bezel:
#  - row 118: still visible at y 769..772 (inside the normal cell).
#  - row 119: only shows up on line y=774 (background 96 -> ink ~72).
LECT_Y119 = 774
LECT_TINTA_Y119 = 88.0

# Ryujinx touch -> canvas pixel (in the reference white canvas space):
#   column = floor((X - TOQUE_X0) / TOQUE_PX),  X(c) = TOQUE_X0 + (c+0.5)*TOQUE_PX
#   row    = floor((Y - TOQUE_Y0) / TOQUE_PX),  Y(r) = TOQUE_Y0 + (r+0.5)*TOQUE_PX
TOQUE_X0, TOQUE_Y0 = 310.65, 289.62
TOQUE_PX = 4.0625

# Editor UI (reference screen coordinates).
BOTON_LIMPIAR = (238, 157)
BARRA_Y = 163
HERRAMIENTAS = {
    "eraser_s": {"click": (940, 160), "cx": 948},
    "pen_s":    {"click": (1055, 160), "cx": 1065},
    "eraser_m": {"click": (1189, 160), "cx": 1188},
    "pen_m":    {"click": (1305, 160), "cx": 1305},
    "eraser_l": {"click": (1425, 160), "cx": 1430},
    "pen_l":    {"click": (1560, 160), "cx": 1547},
}
RATON_NEUTRO = (960, 14)

# Delays (s): move, press, drag, release. Measured for ~30 FPS.
PERFIL_RAPIDO = {"pre": 0.04, "down": 0.04, "mv": 0.05, "post": 0.08,
                 "tap_pre": 0.05, "tap_down": 0.10, "tap_post": 0.12}
PERFIL_LENTO = {"pre": 0.08, "down": 0.08, "mv": 0.10, "post": 0.16,
                "tap_pre": 0.10, "tap_down": 0.18, "tap_post": 0.22}


class Interrumpido(Exception):
    pass


# --------------------------------------------------------------------------------------
# Image: perceptual tone mapping and 1-bit dithering
# --------------------------------------------------------------------------------------
# Source pixels darker/brighter than these L* values stay solid ink/blank.
UMBRAL_NEGRO_LSTAR = 0.06
UMBRAL_BLANCO_LSTAR = 0.94
# Mild unsharp mask on lightness to keep outlines crisp before dithering.
ENFOQUE_RADIO = 1.0
ENFOQUE_PORCENTAJE = 60
ENFOQUE_UMBRAL = 2
# Ordered Bayer 8x8 threshold matrix (0..63).
BAYER_8 = np.array([
    [0, 32, 8, 40, 2, 34, 10, 42],
    [48, 16, 56, 24, 50, 18, 58, 26],
    [12, 44, 4, 36, 14, 46, 6, 38],
    [60, 28, 52, 20, 62, 30, 54, 22],
    [3, 35, 11, 43, 1, 33, 9, 41],
    [51, 19, 59, 27, 49, 17, 57, 25],
    [15, 47, 7, 39, 13, 45, 5, 37],
    [63, 31, 55, 23, 61, 29, 53, 21],
], dtype=np.float64)
METODOS_DITHER = ("floyd", "atkinson", "bayer", "none")


def _srgb_a_lineal(c):
    """Convert sRGB values in 0..1 to linear light."""
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def _lineal_a_lstar(y):
    """Convert linear luminance 0..1 to CIE L* lightness 0..1."""
    f = np.where(y > 0.008856, np.cbrt(y), 7.787 * y + 16.0 / 116.0)
    return np.clip((116.0 * f - 16.0) / 100.0, 0.0, 1.0)


def _lstar_srgb(rgb):
    """Perceptual lightness (L*, 0..1) of an sRGB float image (0..1)."""
    lin = _srgb_a_lineal(rgb)
    y = lin[..., 0] * 0.2126 + lin[..., 1] * 0.7152 + lin[..., 2] * 0.0722
    return _lineal_a_lstar(y)


def _lstar_gris(nivel):
    """Perceptual lightness (L*, 0..1) of a grayscale level 0..255."""
    g = float(np.clip(nivel, 0, 255)) / 255.0
    return float(_lineal_a_lstar(_srgb_a_lineal(np.float64(g))))


def _enfocar_lstar(lstar):
    """Apply a mild unsharp mask to lightness before dithering."""
    im = Image.fromarray(np.clip(lstar * 255.0, 0, 255).astype(np.uint8), "L")
    im = im.filter(ImageFilter.UnsharpMask(
        radius=ENFOQUE_RADIO, percent=ENFOQUE_PORCENTAJE, threshold=ENFOQUE_UMBRAL))
    return np.asarray(im, dtype=np.float64) / 255.0


def _tono_desde_lstar(lstar_crudo, lstar_enfocado, umbral=128, invertir=False):
    """Map lightness 0..1 to a blank-white probability 0..1 (0 = solid ink)."""
    t = _lstar_gris(umbral)
    if t <= 0.0:
        tono = np.ones_like(lstar_enfocado)
    elif t >= 1.0:
        tono = np.where(lstar_crudo > UMBRAL_BLANCO_LSTAR, 1.0, 0.0)
    else:
        tono = np.empty_like(lstar_enfocado)
        oscuro = lstar_enfocado < t
        tono[oscuro] = 0.5 * lstar_enfocado[oscuro] / t
        claro = ~oscuro
        tono[claro] = 0.5 + 0.5 * (lstar_enfocado[claro] - t) / (1.0 - t)
        tono = np.clip(tono, 0.0, 1.0)
        # Keep source black/white areas solid so outlines and flat whites stay clean.
        tono = np.where(lstar_crudo < UMBRAL_NEGRO_LSTAR, 0.0,
                        np.where(lstar_crudo > UMBRAL_BLANCO_LSTAR, 1.0, tono))
    if invertir:
        tono = 1.0 - tono
    return tono


def _dither_floyd(tono):
    """Serpentine Floyd-Steinberg error diffusion. Returns True = ink."""
    h, w = tono.shape
    buf = np.array(tono, dtype=np.float64, copy=True)
    tinta = np.zeros((h, w), dtype=bool)
    for y in range(h):
        izquierda_a_derecha = (y % 2 == 0)
        xs = range(w) if izquierda_a_derecha else range(w - 1, -1, -1)
        d = 1 if izquierda_a_derecha else -1
        for x in xs:
            v = buf[y, x]
            if v < 0.0:
                v = 0.0
            elif v > 1.0:
                v = 1.0
            blanco = v >= 0.5
            tinta[y, x] = not blanco
            err = v - (1.0 if blanco else 0.0)
            xd = x + d
            if 0 <= xd < w:
                buf[y, xd] += err * 7.0 / 16.0
            if y + 1 < h:
                if 0 <= x - d < w:
                    buf[y + 1, x - d] += err * 3.0 / 16.0
                buf[y + 1, x] += err * 5.0 / 16.0
                if 0 <= xd < w:
                    buf[y + 1, xd] += err * 1.0 / 16.0
    return tinta


def _dither_atkinson(tono):
    """Atkinson error diffusion (ignores 25% of the error). True = ink."""
    h, w = tono.shape
    buf = np.array(tono, dtype=np.float64, copy=True)
    tinta = np.zeros((h, w), dtype=bool)
    for y in range(h):
        for x in range(w):
            v = buf[y, x]
            if v < 0.0:
                v = 0.0
            elif v > 1.0:
                v = 1.0
            blanco = v >= 0.5
            tinta[y, x] = not blanco
            err = (v - (1.0 if blanco else 0.0)) / 8.0
            for dy, dx in ((0, 1), (0, 2), (1, -1), (1, 0), (1, 1), (2, 0)):
                yy, xx = y + dy, x + dx
                if 0 <= yy < h and 0 <= xx < w:
                    buf[yy, xx] += err
    return tinta


def _dither_bayer(tono):
    """Ordered 8x8 Bayer dithering. Returns True = ink."""
    h, w = tono.shape
    matriz = (BAYER_8 + 0.5) / 64.0
    umbrales = np.tile(matriz, (h // 8 + 1, w // 8 + 1))[:h, :w]
    return tono < umbrales


def _aplicar_dither(tono, metodo):
    if metodo == "floyd":
        return _dither_floyd(tono)
    if metodo == "atkinson":
        return _dither_atkinson(tono)
    if metodo == "bayer":
        return _dither_bayer(tono)
    raise ValueError("Unknown dithering method: %s" % metodo)


def _es_binaria(gris):
    """True when every grayscale pixel is already pure black or pure white."""
    return bool(np.all((gris <= 0.5) | (gris >= 254.5)))


def cargar_objetivo(ruta, umbral=128, invertir=False, dither="floyd"):
    """Return a boolean mask (120, 320): True = black ink.

    dither="none" keeps the original hard threshold. The other methods convert
    the image to perceptual lightness (CIE L*) and dither it to 1-bit,
    simulating grays through ink density while preserving solid line art.
    """
    if dither not in METODOS_DITHER:
        raise ValueError("Unknown dithering method: %s" % dither)
    im = Image.open(ruta)
    if getattr(im, "is_animated", False):
        im.seek(0)
    if im.mode in ("RGBA", "LA", "P"):
        rgba = im.convert("RGBA")
        fondo = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        im = Image.alpha_composite(fondo, rgba).convert("RGB")
    else:
        im = im.convert("RGB")
    if im.size != (LIENZO_W, LIENZO_H):
        _safe_print("Warning: image is %dx%d; resizing to %dx%d." % (
            im.size[0], im.size[1], LIENZO_W, LIENZO_H))
        im = im.resize((LIENZO_W, LIENZO_H), Image.LANCZOS)
    gris = np.asarray(im.convert("L"), dtype=np.float64)
    if dither == "none" or _es_binaria(gris):
        if invertir:
            return gris >= float(umbral)
        return gris < float(umbral)
    rgb = np.asarray(im, dtype=np.float64) / 255.0
    lstar = _lstar_srgb(rgb)
    lstar_enfocado = _enfocar_lstar(lstar)
    tono = _tono_desde_lstar(lstar, lstar_enfocado, umbral, invertir)
    return _aplicar_dither(tono, dither)


def runs_de_fila(fila):
    """List of [a, b] (inclusive) runs of consecutive True values in a row."""
    out = []
    a = None
    for c, v in enumerate(fila):
        if v and a is None:
            a = c
        elif not v and a is not None:
            out.append((a, c - 1))
            a = None
    if a is not None:
        out.append((a, len(fila) - 1))
    return out


def contar_runs(mask):
    return sum(len(runs_de_fila(mask[r])) for r in range(LIENZO_H))


def vista_previa_ascii(mask, columnas=80, filas=30):
    """ASCII preview in 4x4 pixel blocks; denser symbols mean more ink."""
    rampa = " .:-=+*#%@"
    bx = LIENZO_W // columnas
    by = LIENZO_H // filas
    lineas = []
    for ry in range(filas):
        linea = []
        for cx in range(columnas):
            bloque = mask[ry * by:(ry + 1) * by, cx * bx:(cx + 1) * bx]
            idx = int(round(float(bloque.mean()) * (len(rampa) - 1)))
            linea.append(rampa[idx])
        lineas.append("".join(linea))
    return "\n".join(lineas)


# --------------------------------------------------------------------------------------
# Ryujinx window / mouse / capture (Windows and Linux/X11)
# --------------------------------------------------------------------------------------
def _compilar_patron(titulo):
    try:
        return re.compile(titulo, re.IGNORECASE | re.DOTALL)
    except re.error:
        return re.compile(re.escape(titulo), re.IGNORECASE | re.DOTALL)


class EntornoBase:
    TITULO_DEFECTO = "Ryujinx"

    def __init__(self, titulo=None):
        self.titulo = titulo or self.TITULO_DEFECTO
        self.hwnd = self._buscar_ventana(self.titulo)
        if not self.hwnd:
            raise Interrumpido("No open Ryujinx window found (title: %s)." % self.titulo)
        self.hwnd_previo = self._ventana_activa()
        self.ultimo_cursor = None
        self.boton_abajo = False

    def _buscar_ventana(self, titulo):
        raise NotImplementedError

    def _ventana_activa(self):
        raise NotImplementedError

    def rect(self):
        raise NotImplementedError

    def esta_enfocada(self):
        raise NotImplementedError

    def enfocar(self, hwnd=None):
        raise NotImplementedError

    def restaurar_foco_previo(self):
        if self.hwnd_previo and self.hwnd_previo != self.hwnd:
            self.enfocar(self.hwnd_previo)

    def pos_raton(self):
        raise NotImplementedError

    def mover(self, x, y):
        raise NotImplementedError

    def _boton(self, presionar):
        raise NotImplementedError

    def abajo(self):
        self._boton(True)
        self.boton_abajo = True

    def arriba(self):
        if self.boton_abajo:
            self._boton(False)
            self.boton_abajo = False

    def comprobar_seguridad(self):
        if not self.esta_enfocada():
            raise Interrumpido("Ryujinx lost focus. Drawing stopped.")
        if self.ultimo_cursor is not None:
            px, py = self.pos_raton()
            if abs(px - self.ultimo_cursor[0]) > 2 or abs(py - self.ultimo_cursor[1]) > 2:
                raise Interrumpido("The mouse moved while drawing. Drawing stopped.")

    def capturar(self):
        raise NotImplementedError

    def comprobar_foco(self):
        return self.esta_enfocada()


class EntornoWindows(EntornoBase):
    TITULO_DEFECTO = "Ryujinx"

    def __init__(self, titulo=None):
        if not WIN_LIBS_OK:
            raise RuntimeError("Missing Windows dependencies: pip install pillow numpy mss pywin32")
        self.user32 = ctypes.windll.user32
        self.user32.SetProcessDPIAware()
        super().__init__(titulo)

    def _buscar_ventana(self, titulo):
        patron = _compilar_patron(titulo)
        candidatos = []

        def cb(hwnd, extra):
            if win32gui.IsWindowVisible(hwnd):
                t = win32gui.GetWindowText(hwnd)
                if t and patron.search(t):
                    cls = win32gui.GetClassName(hwnd)
                    if cls not in ("ConsoleWindowClass", "CASCADIA_HOSTING_WINDOW_CLASS"):
                        candidatos.append((hwnd, t))
            return True

        win32gui.EnumWindows(cb, None)
        if not candidatos:
            return None
        for hwnd, t in candidatos:
            if "splatoon" in t.lower():
                return hwnd
        return candidatos[0][0]

    def _ventana_activa(self):
        return win32gui.GetForegroundWindow()

    def rect(self):
        return win32gui.GetWindowRect(self.hwnd)

    def esta_enfocada(self):
        return win32gui.GetForegroundWindow() == self.hwnd

    def enfocar(self, hwnd=None):
        h = self.hwnd if hwnd is None else hwnd
        if win32gui.GetForegroundWindow() == h:
            return True
        if win32gui.IsIconic(h):
            win32gui.ShowWindow(h, win32con.SW_RESTORE)
            time.sleep(0.35)
        # alt-key trick to steal focus
        self.user32.keybd_event(0x12, 0, 0, 0)
        self.user32.keybd_event(0x12, 0, 2, 0)
        try:
            win32gui.SetForegroundWindow(h)
        except Exception:
            pass
        time.sleep(0.3)
        return win32gui.GetForegroundWindow() == h

    def pos_raton(self):
        return win32api.GetCursorPos()

    def mover(self, x, y):
        x, y = int(round(x)), int(round(y))
        self.user32.SetCursorPos(x, y)
        self.ultimo_cursor = (x, y)

    def _boton(self, presionar):
        self.user32.mouse_event(0x0002 if presionar else 0x0004, 0, 0, 0, 0)

    def capturar(self):
        with mss.MSS() as sct:
            img = sct.grab(sct.monitors[1])
            return np.asarray(Image.frombytes("RGB", img.size, img.rgb), dtype=np.float64)


class EntornoX11(EntornoBase):
    """Linux/X11: XTEST mouse, xdotool/i3-msg window handling and XGetImage capture."""

    TITULO_DEFECTO = "Ryujinx.*Splatoon 3"

    def __init__(self, titulo=None):
        try:
            from Xlib import X, display
            from Xlib.ext import xtest
        except ImportError:
            raise RuntimeError("Missing Linux dependencies: pip install pillow numpy python-xlib (and xdotool on the system)")
        if not os.environ.get("DISPLAY"):
            raise RuntimeError("Only X11 is supported (not Wayland): run the script in an X11 session with DISPLAY set.")
        self.X, self.xtest = X, xtest
        self.d = display.Display()
        self.root = self.d.screen().root
        super().__init__(titulo)

    @staticmethod
    def _ids_xdotool(titulo):
        try:
            return subprocess.check_output(["xdotool", "search", "--name", titulo], text=True).split()
        except (OSError, subprocess.CalledProcessError):
            return []

    @staticmethod
    def _geometria_xdotool(wid):
        g = subprocess.check_output(["xdotool", "getwindowgeometry", "--shell", str(wid)], text=True)
        v = dict(l.split("=", 1) for l in g.split())
        return int(v["X"]), int(v["Y"]), int(v["WIDTH"]), int(v["HEIGHT"])

    def _buscar_ventana(self, titulo):
        ids = self._ids_xdotool(titulo)
        if not ids and titulo == self.TITULO_DEFECTO:
            ids = self._ids_xdotool("Ryujinx")
        if not ids:
            return None
        mejor, mejor_area = None, -1
        for s in ids:
            try:
                _, _, w, h = self._geometria_xdotool(s)
            except Exception:
                continue
            if w * h > mejor_area:
                mejor, mejor_area = int(s), w * h
        return mejor if mejor is not None else int(ids[0])

    def _ventana_activa(self):
        try:
            atom = self.d.intern_atom("_NET_ACTIVE_WINDOW")
            prop = self.root.get_full_property(atom, self.X.AnyPropertyType)
            return int(prop.value[0]) if prop and len(prop.value) else None
        except Exception:
            return None

    def rect(self):
        try:
            x, y, w, h = self._geometria_xdotool(self.hwnd)
        except (OSError, subprocess.CalledProcessError, KeyError, ValueError) as ex:
            raise Interrumpido("Could not read the window geometry (xdotool): %s" % ex)
        return x, y, x + w, y + h

    def esta_enfocada(self):
        return self._ventana_activa() == self.hwnd

    def enfocar(self, hwnd=None):
        w = self.hwnd if hwnd is None else hwnd
        if self._ventana_activa() == w:
            return True
        try:
            subprocess.run(["i3-msg", "-q", "[id=%d] focus" % w], check=True)
        except (OSError, subprocess.CalledProcessError):
            try:
                subprocess.run(["xdotool", "windowactivate", "--sync", str(w)], check=True)
            except (OSError, subprocess.CalledProcessError):
                pass
        time.sleep(0.4)
        return self._ventana_activa() == w

    def pos_raton(self):
        p = self.root.query_pointer()
        return p.root_x, p.root_y

    def mover(self, x, y):
        x, y = int(round(x)), int(round(y))
        self.xtest.fake_input(self.d, self.X.MotionNotify, x=x, y=y)
        self.d.sync()
        self.ultimo_cursor = (x, y)

    def _boton(self, presionar):
        self.xtest.fake_input(self.d, self.X.ButtonPress if presionar else self.X.ButtonRelease, 1)
        self.d.sync()

    def capturar(self):
        scr = self.d.screen()
        w, h = scr.width_in_pixels, scr.height_in_pixels
        raw = self.root.get_image(0, 0, w, h, self.X.ZPixmap, 0xFFFFFFFF)
        im = Image.frombytes("RGB", (w, h), raw.data, "raw", "BGRX")
        return np.asarray(im, dtype=np.float64)


def crear_entorno(titulo=None):
    if ES_WINDOWS:
        return EntornoWindows(titulo)
    if ES_LINUX:
        return EntornoX11(titulo)
    raise RuntimeError("Only Windows and Linux/X11 are supported.")


# --------------------------------------------------------------------------------------
# Canvas geometry and readback
# --------------------------------------------------------------------------------------
class Geometria:
    def __init__(self, x0, x1, y0, y1):
        self.x0, self.x1, self.y0, self.y1 = x0, x1, y0, y1
        self.ancho = x1 - x0 + 1
        self.alto = y1 - y0 + 1
        self.k = self.ancho / float(REF_LIENZO_ANCHO)
        self.dx = x0 - REF_LIENZO_X0
        self.dy = y0 - REF_LIENZO_Y0
        # effective readback grid
        self.L = LECT_L + self.dx + (LECT_L - REF_LIENZO_X0) * (self.k - 1.0)
        self.SX = LECT_SX * self.k
        self.T = LECT_T + self.dy + (LECT_T - REF_LIENZO_Y0) * (self.k - 1.0)
        self.SY = LECT_SY * self.k
        self.y119 = int(round(REF_LIENZO_Y0 + (LECT_Y119 - REF_LIENZO_Y0) * self.k + self.dy))

    def pantalla_x(self, x):
        return REF_LIENZO_X0 + (x - REF_LIENZO_X0) * self.k + self.dx

    def pantalla_y(self, y):
        return REF_LIENZO_Y0 + (y - REF_LIENZO_Y0) * self.k + self.dy

    def pantalla(self, x, y):
        return (self.pantalla_x(x), self.pantalla_y(y))

    def toque_col(self, c):
        return TOQUE_X0 + (c + 0.5) * TOQUE_PX

    def toque_fila(self, r):
        return TOQUE_Y0 + (r + 0.5) * TOQUE_PX

    def centro_celda(self, r, c):
        return self.pantalla(self.toque_col(c), self.toque_fila(r))

    def cajas_celdas(self):
        cols = []
        for c in range(LIENZO_W):
            xa = self.L + c * self.SX
            xb = xa + self.SX
            cols.append((int(np.floor(xa + 0.8)), int(np.ceil(xb - 0.8))))
        rows = []
        for r in range(LIENZO_H):
            if r <= 117:
                ya = self.T + r * self.SY
                yb = ya + self.SY
                rows.append((int(np.floor(ya + 0.8)), min(772, int(np.ceil(yb - 0.8)))))
            elif r == 118:
                rows.append((769, 773))
            else:
                rows.append(None)
        return rows, cols


def detectar_lienzo(im):
    lum = im.mean(axis=2)
    maxc = im.max(axis=2)
    x0r, x1r, y0r, y1r = 250, 1680, 250, 810
    sub = (lum[y0r:y1r, x0r:x1r] >= 230) | (maxc[y0r:y1r, x0r:x1r] <= 45)
    cc = sub.sum(axis=0)
    rr = sub.sum(axis=1)
    xs = np.where(cc > 120)[0]
    ys = np.where(rr > 500)[0]
    if len(xs) == 0 or len(ys) == 0:
        raise Interrumpido("White canvas not found in the capture.")
    x0, x1 = int(xs.min()) + x0r, int(xs.max()) + x0r
    y0, y1 = int(ys.min()) + y0r, int(ys.max()) + y0r
    if not (1250 <= x1 - x0 + 1 <= 1350 and 460 <= y1 - y0 + 1 <= 500):
        raise Interrumpido("Unexpected canvas size: %dx%d at (%d,%d)." % (
            x1 - x0 + 1, y1 - y0 + 1, x0, y0))
    g = Geometria(x0, x1, y0, y1)
    if abs(g.k - 1.0) > 0.04 or abs(g.dx) > 40 or abs(g.dy) > 40:
        raise Interrumpido("Canvas does not match the calibration (k=%.3f, dx=%d, dy=%d)." % (
            g.k, g.dx, g.dy))
    return g


def detectar_anillo(im, geom):
    """Find the gray touch-cursor ring (small pen/eraser size)."""
    lum = im.mean(axis=2)
    x0 = max(0, int(280 + geom.dx)); x1 = min(lum.shape[1], int(1640 + geom.dx))
    y0 = max(0, int(260 + geom.dy)); y1 = min(lum.shape[0], int(810 + geom.dy))
    sub = lum[y0:y1, x0:x1]
    m = (sub >= 102) & (sub <= 114)
    # ignore vertical canvas border lines (x ~ L and x ~ right edge)
    for bx in (geom.L, geom.L + LIENZO_W * geom.SX):
        c0 = int(round(bx)) - x0
        for cx in range(c0 - 2, c0 + 3):
            if 0 <= cx < m.shape[1]:
                m[:, cx] = False
    d = m.copy()
    for _ in range(2):
        n = d.copy()
        n[1:, :] |= d[:-1, :]
        n[:-1, :] |= d[1:, :]
        n[:, 1:] |= d[:, :-1]
        n[:, :-1] |= d[:, 1:]
        d = n
    lab = np.zeros(d.shape, dtype=np.int32)
    mejor = None
    ys, xs = np.where(d)
    cur = 0
    for sy, sx in zip(ys, xs):
        if lab[sy, sx]:
            continue
        cur += 1
        dq = deque([(sy, sx)])
        lab[sy, sx] = cur
        pts = []
        while dq:
            cy, cx = dq.popleft()
            if m[cy, cx]:
                pts.append((cy, cx))
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    ny, nx = cy + dy, cx + dx
                    if 0 <= ny < d.shape[0] and 0 <= nx < d.shape[1] and d[ny, nx] and not lab[ny, nx]:
                        lab[ny, nx] = cur
                        dq.append((ny, nx))
        if len(pts) < 15:
            continue
        py = np.array([p[0] for p in pts]) + y0
        px = np.array([p[1] for p in pts]) + x0
        w = int(px.max() - px.min() + 1)
        h = int(py.max() - py.min() + 1)
        if 3 <= w <= 48 and 6 <= h <= 48 and 0.25 <= w / float(h) <= 4.0:
            if mejor is None or len(pts) > mejor[0]:
                mejor = (len(pts), float(px.mean()), float(py.mean()))
    if mejor is None:
        return None
    return (mejor[1], mejor[2])


def leer_celdas(im, geom, anillo=None):
    """Ink coverage 0..1 per cell (120x320) from the capture."""
    lum = im.mean(axis=2)
    H, W = LIENZO_H, LIENZO_W
    out = np.zeros((H, W))
    rows, cols = geom.cajas_celdas()
    oscuro = lum < 80.0
    mascara = np.zeros(lum.shape, dtype=bool)
    if anillo is not None:
        rx, ry = anillo
        ya = max(0, int(ry - 14)); yb = min(lum.shape[0], int(ry + 15))
        xa = max(0, int(rx - 14)); xb = min(lum.shape[1], int(rx + 15))
        yy, xx = np.mgrid[ya:yb, xa:xb]
        cerca = ((xx - rx) ** 2 + (yy - ry) ** 2) <= 13.0 ** 2
        sub = lum[ya:yb, xa:xb]
        mascara[ya:yb, xa:xb] = cerca & (sub >= 80.0) & (sub <= 205.0)

    # Fallback for extreme columns if the transform pushes them out of frame
    cols = [(max(0, a), min(lum.shape[1], b)) for a, b in cols]
    for r in range(H):
        if r <= 118:
            iy0, iy1 = rows[r]
            iy0 = max(0, iy0); iy1 = min(lum.shape[0], iy1)
            for c in range(W):
                ix0, ix1 = cols[c]
                d = oscuro[iy0:iy1, ix0:ix1]
                m = mascara[iy0:iy1, ix0:ix1]
                cnt = int((~m).sum())
                if cnt == 0:
                    out[r, c] = float(d.mean()) if d.size else 0.0
                else:
                    out[r, c] = float((d & ~m).sum()) / cnt
        else:
            y = geom.y119
            fila = lum[y]
            for c in range(W):
                xa = geom.L + c * geom.SX
                xb = xa + geom.SX
                ix0 = max(0, int(np.floor(xa)))
                ix1 = min(fila.shape[0], int(np.ceil(xb)))
                vals = fila[ix0:ix1]
                if vals.size == 0:
                    out[r, c] = 0.0
                else:
                    # The cursor ring (gray ~104..108) covers some pixels of row 119:
                    # ignore those pixels and vote with the rest (ink < 88, background >= 90).
                    conocidos = (vals < 103.0) | (vals > 116.0)
                    if conocidos.any():
                        out[r, c] = float((vals[conocidos] < LECT_TINTA_Y119).mean())
                    else:
                        out[r, c] = 0.0
    return out


def caja_amarilla(im):
    """Return (cx, cy, width, height) of the selected button's yellow outline."""
    sub = im[88:242, 850:1660]
    R, G, B = sub[..., 0], sub[..., 1], sub[..., 2]
    yel = (R > 200) & (G > 180) & (B < 120)
    ys, xs = np.where(yel)
    if len(xs) < 300:
        return None
    x0, x1 = int(xs.min()) + 850, int(xs.max()) + 850
    y0, y1 = int(ys.min()) + 88, int(ys.max()) + 88
    return ((x0 + x1) / 2.0, (y0 + y1) / 2.0, x1 - x0 + 1, y1 - y0 + 1)


# --------------------------------------------------------------------------------------
# Printer
# --------------------------------------------------------------------------------------
class Impresora:
    def __init__(self, entorno, geom, perfil):
        self.e = entorno
        self.g = geom
        self.p = perfil
        self.herramienta = None
        self.ultimo_toque = None

    def _clic_ui(self, x, y, hold=0.08, espera=0.35):
        e = self.e
        e.enfocar()
        sx, sy = self.g.pantalla(x, y)
        e.comprobar_seguridad()
        e.mover(sx, sy)
        time.sleep(0.07)
        e.abajo()
        time.sleep(hold)
        e.arriba()
        time.sleep(espera)
        if not e.esta_enfocada():
            raise Interrumpido("Ryujinx lost focus after a click.")

    def _mover_neutro(self):
        sx, sy = self.g.pantalla(*RATON_NEUTRO)
        self.e.mover(sx, sy)
        time.sleep(0.12)

    def seleccionar(self, nombre):
        """Click the tool and verify the yellow outline."""
        info = HERRAMIENTAS[nombre]
        e = self.e
        for intento in range(2):
            self._clic_ui(info["click"][0], info["click"][1], 0.08, 0.38)
            self._mover_neutro()
            im = e.capturar()
            caja = caja_amarilla(im)
            if caja is not None:
                cx, cy, w, h = caja
                esperado_x = self.g.pantalla_x(info["cx"])
                ok = (abs(cx - esperado_x) <= 12 and abs(cy - BARRA_Y) <= 10
                      and 100 <= w <= 125 and 118 <= h <= 136)
                if ok:
                    self.herramienta = nombre
                    return
            time.sleep(0.25)
        raise Interrumpido("Could not select tool '%s' (yellow outline not detected)." % nombre)

    def limpiar(self):
        """Press Clear, choose the small eraser and leave the ring at a known point."""
        self._clic_ui(BOTON_LIMPIAR[0], BOTON_LIMPIAR[1], 0.10, 0.55)
        self._mover_neutro()
        time.sleep(0.25)
        # The small eraser leaves the small ring; a tap on a white cell does not change the canvas
        if self.herramienta != "eraser_s":
            self.seleccionar("eraser_s")
        e = self.e
        p = self.p
        sx, sy = self.g.centro_celda(60, 160)
        e.comprobar_seguridad()
        e.mover(sx, sy)
        time.sleep(p["tap_pre"])
        e.abajo()
        time.sleep(p["tap_down"])
        e.arriba()
        time.sleep(p["tap_post"])
        self.ultimo_toque = (sx, sy)
        im, cobertura, anillo = self.capturar_y_leer()
        sucias = int((cobertura > 0.5).sum())
        if sucias > 0:
            raise Interrumpido("Canvas was not blank after pressing Clear (%d cells with ink)." % sucias)
        return im, cobertura, anillo

    def _trazar(self, r, ca, cb):
        e = self.e
        p = self.p
        x0, y0 = self.g.centro_celda(r, ca)
        x1, y1 = self.g.centro_celda(r, cb)
        e.comprobar_seguridad()
        if not e.esta_enfocada():
            raise Interrumpido("Ryujinx is not in the foreground.")
        if ca == cb:
            e.mover(x0, y0)
            time.sleep(p["tap_pre"])
            e.comprobar_seguridad()
            e.abajo()
            time.sleep(p["tap_down"])
            e.arriba()
            time.sleep(p["tap_post"])
            self.ultimo_toque = (x0, y0)
        else:
            e.mover(x0, y0)
            time.sleep(p["pre"])
            e.comprobar_seguridad()
            e.abajo()
            time.sleep(p["down"])
            e.mover(x1, y1)
            time.sleep(p["mv"])
            e.arriba()
            time.sleep(p["post"])
            self.ultimo_toque = (x1, y1)

    def ejecutar_runs(self, runs_por_fila, etiqueta):
        total = sum(len(v) for v in runs_por_fila.values())
        hechos = 0
        t0 = time.time()
        for r in sorted(runs_por_fila):
            for (ca, cb) in runs_por_fila[r]:
                self._trazar(r, ca, cb)
                hechos += 1
                if hechos % 50 == 0 or hechos == total:
                    _safe_print("  %s: %d/%d strokes (%.1fs)" % (etiqueta, hechos, total, time.time() - t0))
        return total

    def capturar_y_leer(self):
        self._mover_neutro()
        time.sleep(0.18)
        im = self.e.capturar()
        # The cursor ring stays at the last touched point on the canvas;
        # we track it with self.ultimo_toque instead of relying on detecting it.
        anillo = self.ultimo_toque
        cobertura = leer_celdas(im, self.g, anillo)
        return im, cobertura, anillo


def runs_de_diferencia(mask):
    out = {}
    for r in range(LIENZO_H):
        rr = runs_de_fila(mask[r])
        if rr:
            out[r] = rr
    return out


def guardar_lienzo(cobertura, ruta):
    img = np.where(cobertura > 0.5, 0, 255).astype(np.uint8)
    Image.fromarray(img, mode="L").save(ruta)


def guardar_mascara(mask, ruta):
    """Save a 320x120 1-bit mask (True = black ink) as a PNG."""
    img = np.where(mask, 0, 255).astype(np.uint8)
    Image.fromarray(img, mode="L").convert("1", dither=Image.Dither.NONE).save(ruta)


# --------------------------------------------------------------------------------------
# Main program
# --------------------------------------------------------------------------------------
def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Draw a 320x120 (1-bit) image in the Splatoon 3 post editor on Ryujinx.")
    parser.add_argument("image", nargs="?", help="input PNG (320x120; resized if different)")
    parser.add_argument("--invert", action="store_true", help="treat light pixels as ink (inverts the mask)")
    parser.add_argument("--threshold", type=int, default=128,
                        help="grayscale threshold 0..255; tone-curve midpoint in dither modes (default 128)")
    parser.add_argument("--dither", choices=METODOS_DITHER, default="floyd",
                        help="shading method: floyd (default, best fidelity), atkinson (cleaner/fewer strokes), "
                             "bayer (ordered pattern), none (plain hard threshold)")
    parser.add_argument("--preview", action="store_true", help="show the final 1-bit mask in ASCII and exit")
    parser.add_argument("--save-mask", metavar="PATH",
                        help="save the processed 320x120 1-bit mask as PNG and exit without touching the game")
    parser.add_argument("--no-draw", action="store_true", help="compute the plan and exit without touching the game")
    parser.add_argument("--verify-only", action="store_true", help="only read the canvas and compare it; do not draw")
    parser.add_argument("--diagnose", action="store_true", help="show geometry, tool, cursor ring and differences")
    parser.add_argument("--rounds", type=int, default=6, help="maximum correction rounds (default 6)")
    parser.add_argument("--slow", action="store_true", help="longer pauses (useful if the game runs slowly)")
    parser.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    parser.add_argument("--no-clear", action="store_true", help="do not press Clear before starting")
    parser.add_argument("--save-canvas", metavar="PATH", help="save the final readback as a 320x120 PNG")
    parser.add_argument("--title", default=None,
                        help="regex for the Ryujinx window title (default 'Ryujinx' on Windows and "
                             "'Ryujinx.*Splatoon 3' on Linux/X11)")
    args = parser.parse_args(argv)

    if not args.image and not (args.verify_only or args.diagnose):
        parser.error("Missing input image.")

    objetivo = None
    if args.image:
        try:
            objetivo = cargar_objetivo(args.image, args.threshold, args.invert, args.dither)
        except Exception as ex:
            _safe_print("Could not read the image: %s" % ex)
            return 1
        _safe_print("Target: %s -> %d ink cells, %d horizontal runs (dither=%s)." % (
            args.image, int(objetivo.sum()), contar_runs(objetivo), args.dither))

    if args.preview:
        if objetivo is None:
            parser.error("--preview requires an image.")
        _safe_print(vista_previa_ascii(objetivo))
        if not args.save_mask:
            return 0

    if args.save_mask:
        if objetivo is None:
            parser.error("--save-mask requires an image.")
        guardar_mascara(objetivo, args.save_mask)
        _safe_print("Mask saved to %s" % args.save_mask)
        return 0

    try:
        entorno = crear_entorno(args.title)
    except Exception as ex:
        _safe_print("ERROR: %s" % ex)
        return 1

    try:
        rect = entorno.rect()
        L, T, R, B = rect
        _safe_print("Ryujinx: hwnd=%s rect=(%d,%d,%d,%d) %dx%d" % (entorno.hwnd, L, T, R, B, R - L, B - T))
        if not entorno.comprobar_foco():
            _safe_print("Focusing Ryujinx...")
            if not entorno.enfocar():
                raise Interrumpido("Could not bring Ryujinx to the foreground.")
        time.sleep(0.25)
        im0 = entorno.capturar()
        geom = detectar_lienzo(im0)
        _safe_print("Canvas detected: x %d..%d (%d px) y %d..%d (%d px); scale=%.4f offset=(%d,%d)" % (
            geom.x0, geom.x1, geom.ancho, geom.y0, geom.y1, geom.alto, geom.k, geom.dx, geom.dy))
        _safe_print("Mapping: col 0..319 -> X %.0f..%.0f ; row 0..119 -> Y %.0f..%.0f" % (
            geom.centro_celda(0, 0)[0], geom.centro_celda(0, 319)[0],
            geom.centro_celda(0, 0)[1], geom.centro_celda(119, 0)[1]))
    except Interrumpido as ex:
        _safe_print("ERROR: %s" % ex)
        return 1

    perfil = PERFIL_LENTO if args.slow else PERFIL_RAPIDO
    imp = Impresora(entorno, geom, perfil)

    def diagnostico_o_lectura():
        anillo = detectar_anillo(im0, geom)
        caja = caja_amarilla(im0)
        if anillo is not None:
            _safe_print("Cursor ring detected at (%.1f, %.1f)" % anillo)
        else:
            _safe_print("Cursor ring not detected.")
        if caja is not None:
            _safe_print("Selected tool (yellow outline): center=(%.1f, %.1f) size=%dx%d" % caja)
        else:
            _safe_print("No tool yellow outline detected.")
        cobertura = leer_celdas(im0, geom, anillo)
        actual = cobertura > 0.5
        _safe_print("Current canvas: %d ink cells." % int(actual.sum()))
        if objetivo is not None:
            faltan = objetivo & ~actual
            sobran = actual & ~objetivo
            _safe_print("Difference: missing %d cells (%d runs), extra %d cells (%d runs)." % (
                int(faltan.sum()), contar_runs(faltan), int(sobran.sum()), contar_runs(sobran)))
        if args.save_canvas:
            guardar_lienzo(cobertura, args.save_canvas)
            _safe_print("Readback saved to %s" % args.save_canvas)
        return cobertura

    if args.diagnose or args.verify_only:
        cobertura = diagnostico_o_lectura()
        if args.verify_only and objetivo is not None:
            actual = cobertura > 0.5
            return 0 if np.array_equal(actual, objetivo) else 1
        return 0

    if args.no_draw:
        anillo = detectar_anillo(im0, geom) or imp.ultimo_toque
        cobertura = leer_celdas(im0, geom, anillo)
        actual = cobertura > 0.5
        faltan = runs_de_diferencia(objetivo & ~actual)
        sobran = runs_de_diferencia(actual & ~objetivo)
        nf = sum(len(v) for v in faltan.values())
        ns = sum(len(v) for v in sobran.values())
        _safe_print("Plan (no drawing): missing %d runs, extra %d runs." % (nf, ns))
        est = (sum(0.24 if a == b else 0.29 for v in faltan.values() for a, b in v)
               + sum(0.24 if a == b else 0.29 for v in sobran.values() for a, b in v))
        _safe_print("Estimated stroke time: %.0f s (excluding captures)." % est)
        return 0

    # Real drawing
    nf = contar_runs(objetivo)
    _safe_print("Up to %d strokes (pen) will be drawn and corrected with the eraser if needed." % nf)
    if not args.yes:
        try:
            r = input("Draw now? [y/N]: ").strip().lower()
        except EOFError:
            r = ""
        if r not in ("y", "yes"):
            _safe_print("Cancelled.")
            return 0

    exito = False
    codigo = 1
    try:
        entorno.enfocar()
        if not args.no_clear:
            _safe_print("Clearing canvas...")
            imp.limpiar()
            _safe_print("Canvas is blank.")
        else:
            # without clearing: the ring can be anywhere; detect it in the first capture
            im_tmp = entorno.capturar()
            imp.ultimo_toque = detectar_anillo(im_tmp, geom)

        for ronda in range(1, max(1, args.rounds) + 1):
            im, cobertura, anillo = imp.capturar_y_leer()
            actual = cobertura > 0.5
            faltan = objetivo & ~actual
            sobran = actual & ~objetivo
            nf, ns = int(faltan.sum()), int(sobran.sum())
            _safe_print("Round %d: missing %d cells (%d runs), extra %d cells (%d runs)." % (
                ronda, nf, contar_runs(faltan), ns, contar_runs(sobran)))
            if args.save_canvas:
                guardar_lienzo(cobertura, args.save_canvas)
            if nf == 0 and ns == 0:
                exito = True
                codigo = 0
                _safe_print("Done: the canvas matches the image.")
                break

            if ns > 0:
                if imp.herramienta != "eraser_s":
                    imp.seleccionar("eraser_s")
                runs_borrar = runs_de_diferencia(sobran)
                _safe_print(" Erasing %d strokes..." % sum(len(v) for v in runs_borrar.values()))
                imp.ejecutar_runs(runs_borrar, "eraser")
                im, cobertura, anillo = imp.capturar_y_leer()
                actual = cobertura > 0.5
                faltan = objetivo & ~actual
                sobran = actual & ~objetivo
                _safe_print(" After erasing: missing %d cells, extra %d cells." % (
                    int(faltan.sum()), int(sobran.sum())))
                if args.save_canvas:
                    guardar_lienzo(cobertura, args.save_canvas)

            if int(faltan.sum()) > 0:
                if imp.herramienta != "pen_s":
                    imp.seleccionar("pen_s")
                runs_dibujar = runs_de_diferencia(faltan)
                _safe_print(" Drawing %d strokes..." % sum(len(v) for v in runs_dibujar.values()))
                imp.ejecutar_runs(runs_dibujar, "pen")

        if not exito:
            im, cobertura, anillo = imp.capturar_y_leer()
            actual = cobertura > 0.5
            faltan = int((objetivo & ~actual).sum())
            sobran = int((actual & ~objetivo).sum())
            _safe_print("Out of rounds: missing %d cells, extra %d cells." % (faltan, sobran))
            if args.save_canvas:
                guardar_lienzo(cobertura, args.save_canvas)
            codigo = 1
    except KeyboardInterrupt:
        _safe_print("\nInterrupted by the user (Ctrl+C).")
        codigo = 130
    except Interrumpido as ex:
        _safe_print("\nSTOPPED: %s" % ex)
        codigo = 2
    finally:
        try:
            entorno.arriba()
        except Exception:
            pass
    return codigo


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception as ex:
        _safe_print("Unexpected error: %s" % ex)
        sys.exit(1)
