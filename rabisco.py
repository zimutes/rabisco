#!/usr/bin/env python3
"""Rabisco, by zimutek: captura uma parte do ecrã e deixa riscar ou escrever por cima.

Feito para GNOME em Wayland e pensado para o touchpad do portátil:
  * o ecrã congela e escolhe-se a zona: ao largar, abre logo o editor, sem botões pelo meio;
  * a app fica residente: o atalho abre a captura logo e a imagem copiada continua
    na área de transferência depois de fechar a janela (em Wayland perdia-se);
  * Ctrl premido = caneta em baixo (desenhar sem segurar o clique do touchpad);
  * formas com clique no início e clique no fim, sem arrastar;
  * traço estabilizado e endireitado quando quase reto.

Uso:  rabisco               captura (ou pede-a à instância que já está a correr)
      rabisco --background  arranca residente, sem capturar (para o arranque da sessão)
      rabisco --abrir F...  abre imagens existentes para anotar
      rabisco --sair        termina a instância residente
"""
import gc
import math
import os
import random
import re
import sys
import time

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Gdk', '4.0')
gi.require_version('Adw', '1')
gi.require_version('Xdp', '1.0')
gi.require_version('PangoCairo', '1.0')
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Graphene, Gtk, Pango, PangoCairo, Xdp  # noqa: E402
import cairo  # noqa: E402

APP_ID = 'pt.zimutes.Rabisco'

COLORS = [
    ('Vermelho', (0.88, 0.11, 0.14)),
    ('Amarelo', (0.98, 0.84, 0.13)),
    ('Verde', (0.15, 0.70, 0.40)),
    ('Azul', (0.11, 0.44, 0.85)),
    ('Preto', (0.08, 0.08, 0.08)),
    ('Branco', (1.0, 1.0, 1.0)),
]
PEN_SIZES = [2, 4, 7, 12]
MARKER_SIZES = [10, 16, 24, 36]
TEXT_SIZES = [16, 22, 30, 44]
SIZE_DOTS = [3, 6, 10, 15]

# id, nome, tecla, cor por omissão, espessura por omissão
TOOLS = [
    ('pen', 'Caneta', 'p', 0, 1),
    ('marker', 'Marcador', 'm', 1, 1),
    ('arrow', 'Seta', 'a', 0, 1),
    ('rect', 'Retângulo', 'r', 0, 1),
    ('ellipse', 'Elipse', 'e', 0, 1),
    ('text', 'Texto', 't', 0, 1),
    ('censor', 'Censurar', 'b', 0, 1),
]
TOOL_KEYS = {key: tid for tid, _, key, _, _ in TOOLS}
SHAPES = {'arrow', 'rect', 'ellipse', 'censor'}
FREEHAND = {'pen', 'marker'}

SMOOTHING = 0.35  # estabilizador: 1 = sem efeito; mais baixo = traço mais suave
CLICK_SLOP = 4    # px de ecrã: um arrasto mais curto do que isto conta como clique

CTRL = Gdk.ModifierType.CONTROL_MASK
SHIFT = Gdk.ModifierType.SHIFT_MASK
CTRL_KEYS = {Gdk.KEY_Control_L, Gdk.KEY_Control_R}
MODIFIER_KEYS = CTRL_KEYS | {
    Gdk.KEY_Shift_L, Gdk.KEY_Shift_R, Gdk.KEY_Alt_L, Gdk.KEY_Alt_R,
    Gdk.KEY_Super_L, Gdk.KEY_Super_R, Gdk.KEY_ISO_Level3_Shift, Gdk.KEY_Caps_Lock,
}

HINT_SELECT = 'Arrasta, ou clica em dois cantos   ·   Enter: ecrã inteiro   ·   Esc: cancelar'
HINT = ('Ctrl premido: desenha sem clicar   ·   Formas: clique no início e clique no fim   ·   '
        'Shift: a direito   ·   Ctrl+C: copiar   ·   Ctrl+S: guardar   ·   Esc: fechar')
HINT_CLICK = 'Clique onde a forma acaba   ·   Shift: a direito   ·   Esc: cancelar'
HINT_TEXT = 'Escreve   ·   Enter: termina   ·   Shift+Enter: nova linha   ·   Esc: cancelar'

CSS = """
.rb-tool { min-width: 38px; min-height: 38px; padding: 0 2px; }
.rb-swatch { min-width: 30px; min-height: 30px; padding: 0; border-radius: 999px; }
.rb-hint { font-size: 0.86em; padding: 5px 12px; }
.rb-select { background: black; }
.rb-select-hint { margin-top: 56px; padding: 9px 18px; border-radius: 999px;
                  color: white; background-color: rgba(0, 0, 0, 0.75); }
.rb-canvas { background-color: rgba(127, 127, 127, 0.12); }
"""


def log(*args):
    print('rabisco:', *args, file=sys.stderr, flush=True)


# ---------------------------------------------------------------- geometria

def norm_rect(p0, p1):
    return min(p0[0], p1[0]), min(p0[1], p1[1]), abs(p1[0] - p0[0]), abs(p1[1] - p0[1])


def snap_angle(p0, p, step_deg=15):
    dx, dy = p[0] - p0[0], p[1] - p0[1]
    length = math.hypot(dx, dy)
    step = math.radians(step_deg)
    ang = round(math.atan2(dy, dx) / step) * step
    return p0[0] + length * math.cos(ang), p0[1] + length * math.sin(ang)


def square_end(p0, p):
    dx, dy = p[0] - p0[0], p[1] - p0[1]
    s = max(abs(dx), abs(dy))
    return p0[0] + math.copysign(s, dx), p0[1] + math.copysign(s, dy)


def straighten(pts, kind, zoom):
    """Um traço quase reto passa a reto; quase horizontal ou vertical fica alinhado."""
    if len(pts) < 3:
        return pts
    (x0, y0), (x1, y1) = pts[0], pts[-1]
    dx, dy = x1 - x0, y1 - y0
    length = math.hypot(dx, dy)
    if length * zoom < 30:
        return pts
    tol = max(3 / zoom, (0.06 if kind == 'marker' else 0.03) * length)
    for x, y in pts:
        dev = abs(dx * (y0 - y) - (x0 - x) * dy) / length
        t = ((x - x0) * dx + (y - y0) * dy) / length
        if dev > tol or t < -tol or t > length + tol:
            return pts
    snap = math.sin(math.radians(7 if kind == 'marker' else 4))
    if abs(dy) <= length * snap:
        ym = (y0 + y1) / 2
        return [(x0, ym), (x1, ym)]
    if abs(dx) <= length * snap:
        xm = (x0 + x1) / 2
        return [(xm, y0), (xm, y1)]
    return [pts[0], pts[-1]]


# ---------------------------------------------------------------- desenho

def trace_smooth(cr, pts):
    cr.move_to(*pts[0])
    if len(pts) < 3:
        cr.line_to(*pts[-1])
        return
    cx, cy = pts[0]
    for i in range(1, len(pts) - 1):
        px, py = pts[i]
        mx, my = (px + pts[i + 1][0]) / 2, (py + pts[i + 1][1]) / 2
        cr.curve_to(cx + 2 / 3 * (px - cx), cy + 2 / 3 * (py - cy),
                    mx + 2 / 3 * (px - mx), my + 2 / 3 * (py - my), mx, my)
        cx, cy = mx, my
    cr.line_to(*pts[-1])


def avg_color(surf, x, y, w, h):
    surf.flush()
    data, stride = surf.get_data(), surf.get_stride()
    x0, y0 = max(0, int(x)), max(0, int(y))
    x1, y1 = min(surf.get_width(), int(x + w) + 1), min(surf.get_height(), int(y + h) + 1)
    if x1 <= x0 or y1 <= y0:
        return 0.5, 0.5, 0.5
    nx, ny = min(40, x1 - x0), min(40, y1 - y0)
    r = g = b = 0
    for j in range(ny):
        row = (y0 + j * (y1 - y0) // ny) * stride
        for i in range(nx):
            o = row + (x0 + i * (x1 - x0) // nx) * 4
            b += data[o]
            g += data[o + 1]
            r += data[o + 2]
    n = nx * ny * 255
    return r / n, g / n, b / n


def render_censor(cr, a, src):
    """Blocos com a cor média da zona e ruído aleatório: parece pixelizado,
    mas ao contrário da pixelização verdadeira não guarda nada do original."""
    x, y, w, h = norm_rect(*a['pts'])
    if w < 1 or h < 1:
        return
    # Alinha a pixels inteiros e pinta tudo opaco sem antialiasing:
    # nenhum pixel da borda fica meio misturado com o original.
    x0, y0 = math.floor(x), math.floor(y)
    x1, y1 = math.ceil(x + w), math.ceil(y + h)
    avg = [c * 0.75 + 0.125 for c in avg_color(src, x0, y0, x1 - x0, y1 - y0)]  # mais cinzento: nota-se que foi tapado
    rng = random.Random(a['seed'])
    block = max(6, min(18, round(min(w, h) / 3)))
    cr.set_antialias(cairo.ANTIALIAS_NONE)
    cr.rectangle(x0, y0, x1 - x0, y1 - y0)
    cr.clip_preserve()
    cr.set_source_rgb(*avg)
    cr.fill()
    for yy in range(y0, y1, block):
        for xx in range(x0, x1, block):
            v = rng.uniform(-0.12, 0.12)
            cr.set_source_rgb(*(min(1.0, max(0.0, c + v)) for c in avg))
            cr.rectangle(xx, yy, block, block)
            cr.fill()


def text_layout(cr, a):
    layout = PangoCairo.create_layout(cr)
    fd = Pango.FontDescription.from_string('Sans Bold')
    fd.set_absolute_size(a['size'] * Pango.SCALE)
    layout.set_font_description(fd)
    layout.set_text(a['text'], -1)
    return layout


def render_text(cr, a):
    layout = text_layout(cr, a)
    r, g, b = a['color']
    lum = 0.299 * r + 0.587 * g + 0.114 * b
    halo = (0.08, 0.08, 0.08) if lum > 0.6 else (1.0, 1.0, 1.0)
    cr.move_to(*a['pos'])
    PangoCairo.layout_path(cr, layout)
    cr.set_source_rgba(*halo, 0.9)
    cr.set_line_width(max(2.0, a['size'] / 6))
    cr.stroke_preserve()
    cr.set_source_rgb(r, g, b)
    cr.fill()
    return layout


def render(cr, a, src):
    """Desenha uma anotação, em coordenadas da imagem. src serve à censura."""
    k = a['kind']
    cr.save()
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    cr.set_line_join(cairo.LINE_JOIN_ROUND)
    if k in FREEHAND:
        if k == 'marker':
            cr.set_operator(cairo.OPERATOR_MULTIPLY)
            if len(a['pts']) == 2:
                cr.set_line_cap(cairo.LINE_CAP_BUTT)
        cr.set_source_rgb(*a['color'])
        cr.set_line_width(a['width'])
        trace_smooth(cr, a['pts'])
        cr.stroke()
    elif k == 'arrow':
        (x0, y0), (x1, y1) = a['pts']
        w = a['width']
        length = math.hypot(x1 - x0, y1 - y0)
        if length > 0.5:
            ang = math.atan2(y1 - y0, x1 - x0)
            head = min(max(12.0, w * 3.2 + 8), length * 0.8)
            spread = math.radians(25)
            back = head * math.cos(spread) * 0.85
            cr.set_source_rgb(*a['color'])
            cr.set_line_width(w)
            cr.move_to(x0, y0)
            cr.line_to(x1 - back * math.cos(ang), y1 - back * math.sin(ang))
            cr.stroke()
            cr.move_to(x1, y1)
            for s in (ang - spread, ang + spread):
                cr.line_to(x1 - head * math.cos(s), y1 - head * math.sin(s))
            cr.close_path()
            cr.set_line_width(max(1.0, w * 0.4))
            cr.fill_preserve()
            cr.stroke()
    elif k in ('rect', 'ellipse'):
        x, y, w, h = norm_rect(*a['pts'])
        cr.set_source_rgb(*a['color'])
        cr.set_line_width(a['width'])
        if k == 'rect':
            cr.rectangle(x, y, w, h)
        elif w > 0.5 and h > 0.5:
            cr.save()
            cr.translate(x + w / 2, y + h / 2)
            cr.scale(w / 2, h / 2)
            cr.arc(0, 0, 1, 0, 2 * math.pi)
            cr.restore()
        cr.stroke()
    elif k == 'censor':
        render_censor(cr, a, src)
    elif k == 'text':
        render_text(cr, a)
    cr.restore()


# ---------------------------------------------------------------- ícones

def icon_area(painter, size=20):
    area = Gtk.DrawingArea(content_width=size, content_height=size)

    def draw(widget, cr, w, h):
        c = widget.get_color()
        painter(cr, w, h, (c.red, c.green, c.blue, c.alpha))

    area.set_draw_func(draw)
    return area


def tool_painter(tid):
    def paint(cr, w, h, fg):
        cr.translate(w / 2 - 10, h / 2 - 10)  # grelha de 20x20
        cr.set_source_rgba(*fg)
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        cr.set_line_join(cairo.LINE_JOIN_ROUND)
        if tid == 'pen':
            cr.translate(10, 10)
            cr.rotate(-math.pi / 4)
            cr.rectangle(-8, -2.5, 10, 5)
            cr.fill()
            cr.move_to(3.2, -2.5)
            cr.line_to(8, 0)
            cr.line_to(3.2, 2.5)
            cr.close_path()
            cr.fill()
        elif tid == 'marker':
            cr.set_source_rgba(fg[0], fg[1], fg[2], fg[3] * 0.4)
            cr.rectangle(2, 14, 16, 4.5)
            cr.fill()
            cr.set_source_rgba(*fg)
            cr.translate(11, 7.5)
            cr.rotate(-math.pi / 4)
            cr.rectangle(-6.5, -3, 8, 6)
            cr.fill()
            cr.move_to(2.5, -3)
            cr.line_to(5.5, -1)
            cr.line_to(5.5, 1.5)
            cr.line_to(2.5, 3)
            cr.close_path()
            cr.fill()
        elif tid == 'arrow':
            cr.set_line_width(2.2)
            cr.move_to(4, 16)
            cr.line_to(13, 7)
            cr.stroke()
            cr.move_to(16.5, 3.5)
            cr.line_to(9.6, 5.2)
            cr.line_to(14.8, 10.4)
            cr.close_path()
            cr.fill()
        elif tid == 'rect':
            cr.set_line_width(2)
            cr.rectangle(3, 5, 14, 10)
            cr.stroke()
        elif tid == 'ellipse':
            cr.set_line_width(2)
            cr.save()
            cr.translate(10, 10)
            cr.scale(7.5, 5.5)
            cr.arc(0, 0, 1, 0, 2 * math.pi)
            cr.restore()
            cr.stroke()
        elif tid == 'text':
            cr.set_line_width(2.6)
            cr.set_line_cap(cairo.LINE_CAP_BUTT)
            cr.move_to(4, 4.5)
            cr.line_to(16, 4.5)
            cr.move_to(10, 4.5)
            cr.line_to(10, 17)
            cr.stroke()
        elif tid == 'censor':
            levels = (0.25, 0.6, 0.95)
            for i in range(4):
                for j in range(4):
                    cr.set_source_rgba(fg[0], fg[1], fg[2], fg[3] * levels[(i * 2 + j * 5) % 3])
                    cr.rectangle(2 + i * 4, 2 + j * 4, 4, 4)
                    cr.fill()
    return paint


# ---------------------------------------------------------------- imagens

def texture_to_surface(tex, rect=None):
    """Uma textura (ou só o retângulo x, y, w, h dela) para uma ImageSurface do cairo."""
    dl = Gdk.TextureDownloader.new(tex)
    dl.set_format(Gdk.MemoryFormat.B8G8R8A8_PREMULTIPLIED)  # = cairo ARGB32 em little-endian
    data, stride = dl.download_bytes()
    w, h = tex.get_width(), tex.get_height()
    src = cairo.ImageSurface.create_for_data(bytearray(data.get_data()), cairo.FORMAT_ARGB32, w, h, stride)
    x, y, w, h = rect or (0, 0, w, h)
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, w, h)
    cr = cairo.Context(surf)
    cr.set_source_surface(src, -x, -y)
    cr.paint()
    surf.flush()
    return surf


def cleanup_portal_file(path):
    """O portal do GNOME grava ~/Imagens/Screenshot*.png a cada captura pedida por uma app.
    A imagem já está em memória: apaga esse ficheiro (só esse, e só se for acabado de criar)."""
    pics = GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_PICTURES)
    folder, name = os.path.split(path)
    try:
        fresh = time.time() - os.path.getmtime(path) < 120
        if fresh and folder in (pics, GLib.get_tmp_dir()) and re.fullmatch(r'Screenshot(-\d+)?\.png', name):
            os.remove(path)
    except OSError as e:
        log('não consegui limpar', path, e)


def remove_shot(path):
    """Apaga o ficheiro que o portal acabou de criar para uma captura direta, esteja onde estiver:
    tem o ecrã todo. Se não conseguir, avisa, para não ficar esquecido em disco."""
    try:
        if time.time() - os.path.getmtime(path) > 120:
            raise OSError('o ficheiro não é desta captura')
        os.remove(path)
        return True
    except FileNotFoundError:
        return True
    except OSError as e:
        log('a captura do ecrã inteiro ficou em', path, '-', e)
        return False


def save_dir():
    pics = GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_PICTURES) or os.path.expanduser('~')
    for sub in ('Capturas de ecrã', 'Screenshots'):
        if os.path.isdir(os.path.join(pics, sub)):
            return os.path.join(pics, sub)
    return pics


def collect_garbage():
    gc.collect()  # liberta já as imagens da janela fechada
    return False


def first_monitor():
    mons = Gdk.Display.get_default().get_monitors()
    return mons.get_item(0) if mons.get_n_items() else None


# ---------------------------------------------------------------- seleção da zona

class FrozenScreen(Gtk.Widget):
    """A imagem do ecrã, escurecida fora da zona escolhida. Desenhada pela GPU (sem cairo),
    para a seleção acompanhar o dedo sem atraso."""

    def __init__(self, texture, area):
        super().__init__(hexpand=True, vexpand=True)
        self.texture = texture
        self.area = area    # onde fica a imagem toda, em coordenadas deste monitor (x, y, w, h)
        self.rect = None    # zona escolhida (x, y, w, h)

    def set_rect(self, rect):
        self.rect = rect
        self.queue_draw()

    def do_snapshot(self, snap):
        W, H = self.get_width(), self.get_height()

        def fill(rgba, x, y, w, h):
            if w > 0 and h > 0:
                color = Gdk.RGBA()
                color.red, color.green, color.blue, color.alpha = rgba
                snap.append_color(color, Graphene.Rect().init(x, y, w, h))

        snap.push_clip(Graphene.Rect().init(0, 0, W, H))
        snap.append_texture(self.texture, Graphene.Rect().init(*self.area))
        dim = (0, 0, 0, 0.45)
        if self.rect is None:
            fill(dim, 0, 0, W, H)
            snap.pop()
            return
        x, y, w, h = self.rect
        fill(dim, 0, 0, W, y)
        fill(dim, 0, y + h, W, H - y - h)
        fill(dim, 0, y, x, h)
        fill(dim, x + w, y, W - x - w, h)
        for rgba, d in (((0, 0, 0, 0.6), 2), ((1, 1, 1, 1), 1)):  # contorno visível em claro e escuro
            fill(rgba, x - d, y - d, w + 2 * d, 1)
            fill(rgba, x - d, y + h + d - 1, w + 2 * d, 1)
            fill(rgba, x - d, y - d, 1, h + 2 * d)
            fill(rgba, x + w + d - 1, y - d, 1, h + 2 * d)

        k = self.texture.get_width() / self.area[2]
        layout = self.create_pango_layout(f'{round(w * k)} × {round(h * k)}')
        tw, th = layout.get_pixel_size()
        tx = max(0, min(W - tw - 12, x))
        ty = y + h + 8 if y + h + th + 14 <= H else max(0, y + h - th - 14)
        fill((0, 0, 0, 0.75), tx, ty, tw + 12, th + 6)
        snap.translate(Graphene.Point().init(tx + 6, ty + 3))
        white = Gdk.RGBA()
        white.parse('white')
        snap.append_layout(layout, white)
        snap.pop()


class Selection(Gtk.ApplicationWindow):
    """Uma janela em ecrã inteiro por monitor, com o ecrã congelado. Arrastar e largar, ou clicar
    em dois cantos (mais cómodo no touchpad), escolhe a zona."""

    def __init__(self, app, texture, monitor, desktop):
        super().__init__(application=app, title='Rabisco', decorated=False, css_classes=['rb-select'])
        geo = monitor.get_geometry()
        self.start = None    # primeiro canto
        self.by_click = False
        self.view = FrozenScreen(texture, (desktop.x - geo.x, desktop.y - geo.y, desktop.width, desktop.height))
        self.hint = Gtk.Label(label=HINT_SELECT, halign=Gtk.Align.CENTER, valign=Gtk.Align.START,
                              can_target=False, css_classes=['rb-select-hint'])
        overlay = Gtk.Overlay(child=self.view)
        overlay.add_overlay(self.hint)
        self.set_child(overlay)
        self.set_cursor_from_name('crosshair')

        drag = Gtk.GestureDrag(button=Gdk.BUTTON_PRIMARY)
        drag.connect('drag-begin', self.on_press)
        drag.connect('drag-update', lambda g, ox, oy: self.extend(*self.at(g, ox, oy)))
        drag.connect('drag-end', self.on_release)
        self.view.add_controller(drag)
        cancel = Gtk.GestureClick(button=Gdk.BUTTON_SECONDARY)
        cancel.connect('pressed', lambda *_: self.back())
        self.view.add_controller(cancel)
        motion = Gtk.EventControllerMotion()
        motion.connect('motion', lambda c, x, y: self.by_click and self.extend(x, y))
        self.view.add_controller(motion)
        keys = Gtk.EventControllerKey()
        keys.connect('key-pressed', self.on_key)
        self.add_controller(keys)
        self.connect('close-request', lambda *_: app.end_selection() or True)

        self.set_default_size(geo.width, geo.height)
        self.fullscreen_on_monitor(monitor)

    def at(self, gesture, ox, oy):
        _, x, y = gesture.get_start_point()
        return x + ox, y + oy

    def extend(self, x, y):
        if self.start is None:
            return
        # inteiros: sem frestas entre as faixas escuras e com o contorno nítido
        x = round(max(0, min(self.view.get_width(), x)))
        y = round(max(0, min(self.view.get_height(), y)))
        self.view.set_rect(norm_rect(self.start, (x, y)))

    def on_press(self, gesture, x, y):
        if self.start is None:
            self.start = (round(x), round(y))
            self.hint.set_visible(False)
        self.extend(x, y)

    def on_release(self, gesture, ox, oy):
        if self.start is None:
            return  # cancelado com o dedo em baixo
        self.extend(*self.at(gesture, ox, oy))
        _, _, w, h = self.view.rect
        if w >= CLICK_SLOP and h >= CLICK_SLOP:
            self.finish(self.view.rect)
        elif not self.by_click and math.hypot(ox, oy) < CLICK_SLOP:
            self.by_click = True  # foi um clique: a zona acaba no próximo
        else:
            self.reset()

    def reset(self):
        self.start, self.by_click = None, False
        self.view.set_rect(None)
        self.hint.set_visible(True)

    def back(self):
        if self.start is not None:
            self.reset()
        else:
            self.get_application().end_selection()

    def on_key(self, ctrl, keyval, keycode, state):
        if keyval == Gdk.KEY_Escape:
            self.back()
        elif keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter, Gdk.KEY_space):
            self.finish((0, 0, self.view.get_width(), self.view.get_height()))
        else:
            return False
        return True

    def finish(self, rect):
        """Da zona no monitor para píxeis da imagem, que pode ter mais resolução (escala)."""
        tex, (ax, ay, aw, ah) = self.view.texture, self.view.area
        iw, ih = tex.get_width(), tex.get_height()
        x, y, w, h = rect
        x0, x1 = (max(0, min(iw, round((v - ax) * iw / aw))) for v in (x, x + w))
        y0, y1 = (max(0, min(ih, round((v - ay) * ih / ah))) for v in (y, y + h))
        if x1 > x0 and y1 > y0:
            self.get_application().end_selection(texture_to_surface(tex, (x0, y0, x1 - x0, y1 - y0)))


# ---------------------------------------------------------------- editor

class Editor(Adw.ApplicationWindow):
    def __init__(self, app, image):
        super().__init__(application=app, title='Rabisco')
        self.base = image
        self.iw, self.ih = image.get_width(), image.get_height()
        self.items, self.undone = [], []
        self.composite = None
        self.tool = 'pen'
        self.tool_color = {t[0]: t[3] for t in TOOLS}
        self.tool_size = {t[0]: t[4] for t in TOOLS}
        self.cur = None          # anotação em curso
        self.mode = None         # quem a conduz: 'drag', 'click' (clique-clique) ou 'ctrl'
        self.drag_mode = None
        self.drag_start = (0.0, 0.0)
        self.ctrl_armed = False
        self.text = None         # texto a ser escrito
        self.pointer = None      # última posição do ponteiro, em px do ecrã
        self.zoom, self.pan, self.fit, self.zoom0 = 1.0, (0.0, 0.0), True, 1.0
        self.auto_copied = False
        self.syncing = False
        mon = first_monitor()
        self.img_scale = max(1.0, mon.get_scale()) if mon else 1.0

        self.build_ui()
        self.rebuild()
        self.set_tool('pen')
        self.size_window(mon)
        self.connect('notify::is-active', self.on_active)
        self.connect('close-request', lambda *_: GLib.idle_add(collect_garbage) and False)

    # ---- interface

    def build_ui(self):
        self.canvas = Gtk.DrawingArea(hexpand=True, vexpand=True, focusable=True, css_classes=['rb-canvas'])
        self.canvas.set_draw_func(self.on_draw)

        drag = Gtk.GestureDrag(button=Gdk.BUTTON_PRIMARY)
        drag.connect('drag-begin', self.on_drag_begin)
        drag.connect('drag-update', self.on_drag_update)
        drag.connect('drag-end', self.on_drag_end)
        self.canvas.add_controller(drag)

        motion = Gtk.EventControllerMotion()
        motion.connect('motion', self.on_motion)
        self.canvas.add_controller(motion)

        scroll = Gtk.EventControllerScroll(flags=Gtk.EventControllerScrollFlags.BOTH_AXES)
        scroll.connect('scroll', self.on_scroll)
        self.canvas.add_controller(scroll)

        pinch = Gtk.GestureZoom()
        pinch.connect('begin', lambda *_: setattr(self, 'zoom0', self.zoom))
        pinch.connect('scale-changed', self.on_pinch)
        self.canvas.add_controller(pinch)

        self.keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        self.keys.connect('key-pressed', self.on_key)
        self.keys.connect('key-released', self.on_key_release)
        self.add_controller(self.keys)

        self.im = Gtk.IMMulticontext()
        self.im.set_client_widget(self.canvas)
        self.im.connect('commit', self.on_im_commit)

        self.toasts = Adw.ToastOverlay(child=self.canvas)

        header = Adw.HeaderBar()
        header.pack_start(self.icon_button('camera-photo-symbolic', 'Nova captura (N)',
                                           lambda *_: self.get_application().capture()))
        history = Gtk.Box(css_classes=['linked'])
        self.btn_undo = self.icon_button('edit-undo-symbolic', 'Desfazer (Ctrl+Z)', lambda *_: self.undo())
        self.btn_redo = self.icon_button('edit-redo-symbolic', 'Refazer (Ctrl+Shift+Z)', lambda *_: self.redo())
        history.append(self.btn_undo)
        history.append(self.btn_redo)
        header.pack_start(history)

        center = Gtk.Box(spacing=14)
        tools = Gtk.Box(css_classes=['linked'])
        self.tool_btns = {}
        first = None
        for tid, name, key, _, _ in TOOLS:
            b = Gtk.ToggleButton(tooltip_text=f'{name} ({key.upper()})', css_classes=['rb-tool'],
                                 can_focus=False, focus_on_click=False, child=icon_area(tool_painter(tid)))
            if first is None:
                first = b
            else:
                b.set_group(first)
            b.connect('toggled', self.on_tool_button, tid)
            tools.append(b)
            self.tool_btns[tid] = b
        center.append(tools)

        self.colors_box = Gtk.Box(spacing=2)
        self.swatches = []
        first = None
        for i, (name, rgb) in enumerate(COLORS):
            b = Gtk.ToggleButton(tooltip_text=f'{name} ({i + 1})', css_classes=['flat', 'rb-swatch'],
                                 can_focus=False, focus_on_click=False)
            area = icon_area(self.swatch_painter(rgb, b), 26)
            b.set_child(area)
            if first is None:
                first = b
            else:
                b.set_group(first)
            b.connect('toggled', self.on_swatch, i, area)
            self.colors_box.append(b)
            self.swatches.append(b)
        center.append(self.colors_box)

        self.size_area = icon_area(self.paint_size)
        self.size_btn = Gtk.Button(child=self.size_area, tooltip_text='Espessura (+ / −)', css_classes=['rb-tool'],
                                   can_focus=False, focus_on_click=False)
        self.size_btn.connect('clicked', lambda *_: self.change_size(+1, wrap=True))
        center.append(self.size_btn)
        header.set_title_widget(center)

        copy = Gtk.Button(label='Copiar', tooltip_text='Copiar a imagem (Ctrl+C)', css_classes=['suggested-action'],
                          can_focus=False, focus_on_click=False)
        copy.connect('clicked', lambda *_: self.copy())
        header.pack_end(copy)
        header.pack_end(self.icon_button('document-save-symbolic', 'Guardar (Ctrl+S) · Guardar como… (Ctrl+Shift+S)',
                                         lambda *_: self.save_quick()))

        self.hint = Gtk.Label(label=HINT, xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.END,
                              css_classes=['dim-label', 'rb-hint'])
        footer = Gtk.Box()
        footer.append(self.hint)
        footer.append(Gtk.Label(label='by zimutek', css_classes=['dim-label', 'rb-hint']))

        view = Adw.ToolbarView()
        view.add_top_bar(header)
        view.set_content(self.toasts)
        view.add_bottom_bar(footer)
        self.set_content(view)

    def icon_button(self, icon, tip, cb):
        b = Gtk.Button(icon_name=icon, tooltip_text=tip, css_classes=['rb-tool'], can_focus=False,
                       focus_on_click=False)
        b.connect('clicked', cb)
        return b

    def swatch_painter(self, rgb, button):
        def paint(cr, w, h, fg):
            cx, cy = w / 2, h / 2
            cr.arc(cx, cy, 8, 0, 2 * math.pi)
            cr.set_source_rgb(*rgb)
            cr.fill_preserve()
            cr.set_source_rgba(fg[0], fg[1], fg[2], 0.35)
            cr.set_line_width(1)
            cr.stroke()
            if button.get_active():
                cr.arc(cx, cy, 11.5, 0, 2 * math.pi)
                cr.set_source_rgba(*fg)
                cr.set_line_width(2)
                cr.stroke()
        return paint

    def paint_size(self, cr, w, h, fg):
        d = SIZE_DOTS[self.tool_size[self.tool]]
        cr.arc(w / 2, h / 2, d / 2, 0, 2 * math.pi)
        cr.set_source_rgba(*fg)
        cr.fill()

    def size_window(self, mon):
        mw, mh = 1366, 768
        if mon:
            geo = mon.get_geometry()
            mw, mh = geo.width, geo.height
        lw, lh = self.iw / self.img_scale, self.ih / self.img_scale
        self.set_default_size(int(min(max(lw + 40, 720), mw * 0.92)),
                              int(min(max(lh + 140, 420), mh * 0.9)))

    def set_hint(self):
        if self.text is not None:
            self.hint.set_label(HINT_TEXT)
        elif self.mode == 'click':
            self.hint.set_label(HINT_CLICK)
        else:
            self.hint.set_label(HINT)

    def toast(self, msg):
        self.toasts.add_toast(Adw.Toast(title=msg, timeout=2))

    # ---- ferramenta, cor e espessura

    def on_tool_button(self, button, tid):
        if not self.syncing and button.get_active():
            self.set_tool(tid)

    def on_swatch(self, button, i, area):
        area.queue_draw()
        if not self.syncing and button.get_active():
            self.set_color(i)

    def set_tool(self, tid):
        if self.text is not None:
            self.end_text(keep=True)
        self.discard_cur()
        self.tool = tid
        self.syncing = True
        self.tool_btns[tid].set_active(True)
        self.swatches[self.tool_color[tid]].set_active(True)
        self.syncing = False
        self.colors_box.set_sensitive(tid != 'censor')
        self.size_btn.set_sensitive(tid != 'censor')
        self.size_area.queue_draw()
        self.canvas.set_cursor_from_name('text' if tid == 'text' else 'crosshair')

    def set_color(self, i):
        self.tool_color[self.tool] = i
        self.syncing = True
        self.swatches[i].set_active(True)
        self.syncing = False
        if self.text is not None:
            self.text['color'] = self.rgb()
            self.canvas.queue_draw()

    def change_size(self, delta, wrap=False):
        s = self.tool_size[self.tool] + delta
        s = s % len(PEN_SIZES) if wrap else max(0, min(len(PEN_SIZES) - 1, s))
        self.tool_size[self.tool] = s
        self.size_area.queue_draw()
        if self.text is not None:
            self.text['size'] = TEXT_SIZES[s] / min(1.0, self.zoom)
            self.canvas.queue_draw()

    def rgb(self):
        return COLORS[self.tool_color[self.tool]][1]

    # ---- vista (zoom e deslocação)

    def layout_view(self, W, H):
        if self.fit:
            m = 12
            self.zoom = max(0.02, min((W - 2 * m) / self.iw, (H - 2 * m) / self.ih, 1 / self.img_scale))
        cw, ch = self.iw * self.zoom, self.ih * self.zoom
        px, py = self.pan
        px = (W - cw) / 2 if cw <= W else min(0, max(W - cw, px))
        py = (H - ch) / 2 if ch <= H else min(0, max(H - ch, py))
        self.pan = (round(px), round(py))

    def to_img(self, x, y):
        return (x - self.pan[0]) / self.zoom, (y - self.pan[1]) / self.zoom

    def zoom_at(self, factor, x, y):
        ix, iy = self.to_img(x, y)
        self.zoom = min(8.0, max(0.05, self.zoom * factor))
        self.fit = False
        self.pan = (x - ix * self.zoom, y - iy * self.zoom)
        self.canvas.queue_draw()

    def on_scroll(self, ctrl, dx, dy):
        if self.ctrl_armed:
            self.cancel_ctrl()
        touchpad = ctrl.get_unit() == Gdk.ScrollUnit.SURFACE
        if ctrl.get_current_event_state() & CTRL:
            x, y = self.pointer or (self.canvas.get_width() / 2, self.canvas.get_height() / 2)
            self.zoom_at(math.exp(-dy * (0.01 if touchpad else 0.15)), x, y)
        else:
            k = 1.0 if touchpad else 40.0
            self.pan = (self.pan[0] - dx * k, self.pan[1] - dy * k)
            self.canvas.queue_draw()
        return True

    def on_pinch(self, gesture, scale):
        ok, cx, cy = gesture.get_bounding_box_center()
        if not ok:
            cx, cy = self.canvas.get_width() / 2, self.canvas.get_height() / 2
        self.zoom_at(self.zoom0 * scale / self.zoom, cx, cy)

    def on_draw(self, area, cr, W, H):
        self.layout_view(W, H)
        z, (px, py) = self.zoom, self.pan
        cr.set_source_rgba(0, 0, 0, 0.25)
        cr.rectangle(px - 1, py - 1, self.iw * z + 2, self.ih * z + 2)
        cr.fill()
        cr.translate(px, py)
        cr.scale(z, z)
        cr.rectangle(0, 0, self.iw, self.ih)
        cr.clip()
        cr.set_source_surface(self.composite, 0, 0)
        cr.get_source().set_filter(cairo.FILTER_NEAREST if z >= 2 or z == 1 else cairo.FILTER_GOOD)
        cr.paint()
        if self.cur is not None:
            render(cr, self.cur, self.composite)
        if self.text is not None:
            self.draw_text_edit(cr)

    # ---- anotações

    def start_cur(self, p, mode):
        t, s, k = self.tool, self.tool_size[self.tool], 1 / min(1.0, self.zoom)
        a = {'kind': t, 'color': self.rgb()}
        if t in FREEHAND:
            a.update(pts=[p], smooth=p, width=(MARKER_SIZES if t == 'marker' else PEN_SIZES)[s] * k)
        else:
            a.update(pts=[p, p], width=PEN_SIZES[s] * k)
            if t == 'censor':
                a['seed'] = random.getrandbits(32)
        self.cur, self.mode = a, mode

    def extend(self, p, shift=False):
        a = self.cur
        if a is None:
            return
        if a['kind'] in FREEHAND:
            if shift:
                end = snap_angle(a['pts'][0], p)
                a.update(pts=[a['pts'][0], end], smooth=end, straight=True)
                a.pop('raw_end', None)
                return
            a['straight'] = False
            sx, sy = a['smooth']
            sx += (p[0] - sx) * SMOOTHING
            sy += (p[1] - sy) * SMOOTHING
            last = a['pts'][-1]
            if math.hypot(sx - last[0], sy - last[1]) * self.zoom >= 1.0:
                a['pts'].append((sx, sy))
            a['smooth'], a['raw_end'] = (sx, sy), p
        else:
            p0 = a['pts'][0]
            if shift:
                p = snap_angle(p0, p) if a['kind'] == 'arrow' else square_end(p0, p)
            a['pts'] = [p0, p]

    def extent(self, a):
        xs = [p[0] for p in a['pts']]
        ys = [p[1] for p in a['pts']]
        return max(max(xs) - min(xs), max(ys) - min(ys)) * self.zoom

    def commit(self):
        a, self.cur, self.mode = self.cur, None, None
        self.set_hint()
        if a is None:
            return
        if a['kind'] in FREEHAND:
            end = a.pop('raw_end', None)
            straight = a.pop('straight', False)
            if end and not straight:
                last = a['pts'][-1]
                if math.hypot(end[0] - last[0], end[1] - last[1]) > 0.5:
                    a['pts'].append(end)
            if not straight:
                a['pts'] = straighten(a['pts'], a['kind'], self.zoom)
            a.pop('smooth', None)
        elif self.extent(a) < 3:
            self.canvas.queue_draw()
            return
        self.items.append(a)
        self.undone.clear()
        self.rebuild()

    def discard_cur(self):
        self.cur, self.mode = None, None
        self.set_hint()
        self.canvas.queue_draw()

    def rebuild(self):
        surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, self.iw, self.ih)
        cr = cairo.Context(surf)
        cr.set_source_surface(self.base, 0, 0)
        cr.paint()
        for a in self.items:
            render(cr, a, surf)
        del cr
        surf.flush()
        self.composite = surf
        self.btn_undo.set_sensitive(bool(self.items))
        self.btn_redo.set_sensitive(bool(self.undone))
        self.canvas.queue_draw()

    def undo(self):
        if self.text is not None:
            self.end_text(keep=False)
        elif self.cur is not None:
            self.discard_cur()
        elif self.items:
            self.undone.append(self.items.pop())
            self.rebuild()

    def redo(self):
        if self.undone:
            self.items.append(self.undone.pop())
            self.rebuild()

    # ---- rato e touchpad

    def shift_held(self, ctrl):
        return bool(ctrl.get_current_event_state() & SHIFT)

    def on_drag_begin(self, gesture, x, y):
        self.pointer = self.drag_start = (x, y)
        if self.ctrl_armed:
            self.cancel_ctrl()
        p = self.to_img(x, y)
        if self.tool == 'text':
            if self.text is not None:
                self.end_text(keep=True)
            self.start_text(p)
            self.drag_mode = 'text'
        elif self.cur is not None and self.mode == 'click':
            self.drag_mode = 'finish'
            self.extend(p, self.shift_held(gesture))
        else:
            self.start_cur(p, 'drag')
            self.drag_mode = 'draw'
        self.canvas.queue_draw()

    def on_drag_update(self, gesture, ox, oy):
        x, y = self.drag_start[0] + ox, self.drag_start[1] + oy
        self.pointer = (x, y)
        if self.drag_mode in ('draw', 'finish'):
            self.extend(self.to_img(x, y), self.shift_held(gesture))
            self.canvas.queue_draw()

    def on_drag_end(self, gesture, ox, oy):
        mode, self.drag_mode = self.drag_mode, None
        if mode not in ('draw', 'finish') or self.cur is None:
            return
        x, y = self.drag_start[0] + ox, self.drag_start[1] + oy
        self.extend(self.to_img(x, y), self.shift_held(gesture))
        if mode == 'draw' and math.hypot(ox, oy) < CLICK_SLOP and self.cur['kind'] in SHAPES:
            self.mode = 'click'  # foi um clique: a forma acaba no próximo clique
            self.set_hint()
            self.canvas.queue_draw()
        else:
            self.commit()

    def on_motion(self, ctrl, x, y):
        prev, self.pointer = self.pointer, (x, y)
        state = ctrl.get_current_event_state()
        if self.ctrl_armed:
            if not state & CTRL:  # perdemos o "soltar Ctrl" (p.ex. foco noutro lado)
                self.end_ctrl()
                return
            if self.cur is None:
                self.start_cur(self.to_img(*(prev or (x, y))), 'ctrl')
            if self.mode == 'ctrl':
                self.extend(self.to_img(x, y), bool(state & SHIFT))
                self.canvas.queue_draw()
        elif self.cur is not None and self.mode == 'click':
            self.extend(self.to_img(x, y), bool(state & SHIFT))
            self.canvas.queue_draw()

    # ---- Ctrl premido = caneta em baixo

    def end_ctrl(self):
        self.ctrl_armed = False
        if self.cur is not None and self.mode == 'ctrl':
            if self.extent(self.cur) < 3:
                self.discard_cur()
            else:
                self.commit()

    def cancel_ctrl(self):
        self.ctrl_armed = False
        if self.cur is not None and self.mode == 'ctrl':
            self.discard_cur()

    # ---- teclado

    def on_key(self, ctrl, keyval, keycode, state):
        if keyval in CTRL_KEYS:
            if self.text is None and self.cur is None and self.drag_mode is None and self.tool != 'text':
                self.ctrl_armed = True
            return False
        if keyval not in MODIFIER_KEYS and self.ctrl_armed:
            self.cancel_ctrl()  # era um atalho (Ctrl+C, Ctrl+Z...), não um traço

        if self.text is not None:
            if not state & CTRL:
                return self.text_key(keyval, state)
            self.end_text(keep=True)

        k = Gdk.keyval_to_lower(keyval)
        shift = bool(state & SHIFT)
        if state & CTRL:
            actions = {
                Gdk.KEY_z: self.redo if shift else self.undo,
                Gdk.KEY_y: self.redo,
                Gdk.KEY_c: self.copy,
                Gdk.KEY_s: self.save_as if shift else self.save_quick,
                Gdk.KEY_w: self.close,
                Gdk.KEY_n: self.get_application().capture,
                Gdk.KEY_0: self.fit_view,
            }
            if k in actions:
                actions[k]()
                return True
            return False

        if keyval == Gdk.KEY_Escape:
            if self.cur is not None:
                self.discard_cur()
            else:
                self.close()
            return True
        if keyval in (Gdk.KEY_plus, Gdk.KEY_KP_Add, Gdk.KEY_equal):
            self.change_size(+1)
            return True
        if keyval in (Gdk.KEY_minus, Gdk.KEY_KP_Subtract):
            self.change_size(-1)
            return True
        for base in (Gdk.KEY_1, Gdk.KEY_KP_1):
            if base <= keyval < base + len(COLORS) and self.tool != 'censor':
                self.set_color(keyval - base)
                return True
        if keyval in (Gdk.KEY_0, Gdk.KEY_KP_0):
            self.fit_view()
            return True
        ch = chr(Gdk.keyval_to_unicode(k) or 0)
        if ch in TOOL_KEYS:
            self.set_tool(TOOL_KEYS[ch])
            return True
        if ch == 'n':
            self.get_application().capture()
            return True
        return False

    def on_key_release(self, ctrl, keyval, keycode, state):
        if keyval in CTRL_KEYS and self.ctrl_armed:
            self.end_ctrl()

    def fit_view(self):
        self.fit = True
        self.canvas.queue_draw()

    # ---- texto

    def start_text(self, p):
        size = TEXT_SIZES[self.tool_size['text']] / min(1.0, self.zoom)
        self.text = {'kind': 'text', 'pos': (p[0], p[1] - size * 0.65), 'text': '', 'color': self.rgb(), 'size': size}
        self.canvas.grab_focus()
        self.keys.set_im_context(self.im)
        self.im.focus_in()
        rect = Gdk.Rectangle()
        rect.x, rect.y = int(self.pointer[0]), int(self.pointer[1])
        rect.width, rect.height = 1, int(size * self.zoom)
        self.im.set_cursor_location(rect)
        self.set_hint()

    def end_text(self, keep):
        t, self.text = self.text, None
        self.im.reset()
        self.im.focus_out()
        self.keys.set_im_context(None)
        if keep and t and t['text'].strip():
            self.items.append(t)
            self.undone.clear()
            self.rebuild()
        self.set_hint()
        self.canvas.queue_draw()

    def on_im_commit(self, im, s):
        if self.text is not None:
            self.text['text'] += s
            self.canvas.queue_draw()

    def text_key(self, keyval, state):
        if keyval == Gdk.KEY_Escape:
            self.end_text(keep=False)
        elif keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            if state & SHIFT:
                self.text['text'] += '\n'
            else:
                self.end_text(keep=True)
        elif keyval == Gdk.KEY_BackSpace:
            self.text['text'] = self.text['text'][:-1]
        else:
            code = Gdk.keyval_to_unicode(keyval)  # se o método de entrada não tratou a tecla
            if code >= 32:
                self.text['text'] += chr(code)
        self.canvas.queue_draw()
        return True

    def draw_text_edit(self, cr):
        t, z = self.text, self.zoom
        cr.save()
        layout = render_text(cr, t)
        cr.restore()
        x, y = t['pos']
        _, logical = layout.get_pixel_extents()
        pad = 4 / z
        w = max(logical.width, t['size'] * 0.6)
        h = max(logical.height, t['size'] * 1.2)
        cr.set_line_width(1 / z)
        cr.set_dash([4 / z, 3 / z])
        cr.set_source_rgba(0.5, 0.5, 0.5, 0.9)
        cr.rectangle(x + logical.x - pad, y - pad, w + 2 * pad, h + 2 * pad)
        cr.stroke()
        cr.set_dash([])
        pos = layout.index_to_pos(len(t['text'].encode()))
        cx, cy = x + pos.x / Pango.SCALE, y + pos.y / Pango.SCALE
        cr.set_source_rgb(*t['color'])
        cr.set_line_width(2 / z)
        cr.move_to(cx + 1 / z, cy)
        cr.line_to(cx + 1 / z, cy + pos.height / Pango.SCALE)
        cr.stroke()

    # ---- copiar e guardar

    def texture(self):
        s = self.composite
        s.flush()
        return Gdk.MemoryTexture.new(self.iw, self.ih, Gdk.MemoryFormat.B8G8R8A8_PREMULTIPLIED,
                                     GLib.Bytes.new(bytes(s.get_data())), s.get_stride())

    def put_on_clipboard(self):
        provider = Gdk.ContentProvider.new_for_value(GObject.Value(Gdk.Texture, self.texture()))
        self.get_clipboard().set_content(provider)

    def on_active(self, *_):
        # Como no Snipping Tool: a captura vai logo para a área de transferência.
        if self.is_active() and not self.auto_copied:
            self.auto_copied = True
            self.put_on_clipboard()

    def finish_pending(self):
        """Antes de exportar, o que está no ecrã a meio (texto, ou uma forma à espera do 2.º clique,
        p.ex. uma censura) entra na imagem: a cópia tem de bater com o que se vê."""
        self.ctrl_armed = False
        self.drag_mode = None
        if self.text is not None:
            self.end_text(keep=True)
        if self.cur is not None:
            self.commit()

    def copy(self):
        self.finish_pending()
        self.put_on_clipboard()
        self.toast('Copiado · cola com Ctrl+V')

    def save_quick(self):
        self.finish_pending()
        folder = save_dir()
        stamp = time.strftime('%Y-%m-%d %H-%M-%S')
        path = os.path.join(folder, f'Rabisco {stamp}.png')
        n = 1
        while os.path.exists(path):
            n += 1
            path = os.path.join(folder, f'Rabisco {stamp} ({n}).png')
        self.write_png(path)

    def save_as(self):
        self.finish_pending()
        dialog = Gtk.FileDialog(title='Guardar imagem',
                                initial_name=time.strftime('Rabisco %Y-%m-%d %H-%M-%S.png'),
                                initial_folder=Gio.File.new_for_path(save_dir()))

        def done(dlg, result):
            try:
                f = dlg.save_finish(result)
            except GLib.Error:
                return  # cancelado
            if f:
                self.finish_pending()
                self.write_png(f.get_path())

        dialog.save(self, None, done)

    def write_png(self, path):
        try:
            self.composite.write_to_png(path)
            self.toast(f'Guardado em {os.path.basename(os.path.dirname(path))}/{os.path.basename(path)}')
        except (OSError, cairo.Error) as e:
            self.toast(f'Não consegui guardar: {e}')


# ---------------------------------------------------------------- app

class App(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.portal = None
        self.capturing_since = 0.0
        self.selection = []  # janelas da seleção em curso, uma por monitor

    def do_startup(self):
        Adw.Application.do_startup(self)
        self.hold()  # residente: atalho instantâneo e a área de transferência sobrevive à janela
        css = Gtk.CssProvider()
        css.load_from_string(CSS)
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), css,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.portal = Xdp.Portal.new()

    def do_command_line(self, cmd):
        args = cmd.get_arguments()[1:]
        if '--sair' in args:
            self.quit()
        elif '--abrir' in args:
            for arg in args[args.index('--abrir') + 1:]:
                self.open_file(cmd.create_file_for_arg(arg).get_path())
        elif '--background' not in args:
            self.activate()
        return 0

    def do_activate(self):
        self.capture()

    def capture(self):
        if self.selection:
            self.selection[0].present()
            return
        if time.monotonic() - self.capturing_since < 30:
            return  # já há uma captura a caminho
        self.take_shot(Xdp.ScreenshotFlags.NONE)

    def take_shot(self, flags):
        self.capturing_since = time.monotonic()
        self.portal.take_screenshot(None, flags, None, self.on_shot, flags)

    def on_shot(self, portal, result, flags):
        self.capturing_since = 0.0
        own = flags == Xdp.ScreenshotFlags.NONE
        try:
            path = Gio.File.new_for_uri(portal.take_screenshot_finish(result)).get_path()
        except GLib.Error as e:
            if own:  # sem autorização para ler o ecrã: usa a seleção do próprio GNOME
                log('captura direta indisponível, passo à seleção do GNOME:', e.message)
                self.take_shot(Xdp.ScreenshotFlags.INTERACTIVE)
            elif not e.matches(Gio.io_error_quark(), Gio.IOErrorEnum.CANCELLED):
                log('captura cancelada ou falhada:', e.message)
            return
        if not own:
            if self.open_file(path):
                cleanup_portal_file(path)
            return
        try:
            self.select(Gdk.Texture.new_from_filename(path))
        except GLib.Error as e:
            log('não consegui abrir', path, e.message)
        finally:
            if not remove_shot(path):
                note = Gio.Notification.new('Rabisco: ficou um ficheiro por apagar')
                note.set_body(f'A captura do ecrã inteiro está em {path}')
                self.send_notification('captura-por-apagar', note)

    def select(self, texture):
        monitors = list(Gdk.Display.get_default().get_monitors())
        desktop = monitors[0].get_geometry()
        for m in monitors[1:]:
            desktop = desktop.union(m.get_geometry())
        self.selection = [Selection(self, texture, m, desktop) for m in monitors]
        for window in self.selection:
            window.present()

    def end_selection(self, image=None):
        windows, self.selection = self.selection, []
        if image is not None:
            Editor(self, image).present()  # antes de fechar a seleção, para o foco passar para o editor
        for window in windows:
            window.destroy()
        GLib.idle_add(collect_garbage)

    def open_file(self, path):
        try:
            image = texture_to_surface(Gdk.Texture.new_from_filename(path))
        except GLib.Error as e:
            log('não consegui abrir', path, e.message)
            return False
        Editor(self, image).present()
        return True


if __name__ == '__main__':
    sys.exit(App().run(sys.argv))
