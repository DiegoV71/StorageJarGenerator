# -*- coding: utf-8 -*-
"""储物罐剖面示意图渲染器（参数驱动，实时重绘）。

画法按用户口述规范实现（2026-09-23 重写），步骤固定为：

  1. 先画回转轴线，轴上自**罐底面**起算标 7 个点：
       P1 = 0                         罐底
       P2 = P1 + 内腔底部厚度
       P3 = P1 + 主体高度
       P4 = P3 + 过渡段高度
       P5 = P4 + 直颈高度
       P6 = P4 + 盖子内腔深度
       P7 = P4 + 盖子高度
  2. 每个点向**右侧水平**画一条线，长度 = 该处的半径：
       H1 = 罐体半径              H2 = H3 = 罐体半径 − 壁厚
       H4 = H5 = 颈部半径 − 颈部壁厚
       H6 = 盖子内腔半径          H7 = 盖子半径
  3. 内轮廓：H2末→H3末、H3末→H4末、H4末→H5末（灰虚线）
  4. 外轮廓：H1末→(罐体半径,P2)→(罐体半径,P3)→(颈部半径,P4)→(颈部半径,P5)
  5. 盖子：H7末向下「盖子高度」、H6末向下「盖子内腔深度」，两终点相连

**所有横线长度都是半径** —— 界面上的参数却是直径，所以标注一律写成
「名称 直径/2=半径」（如 `盖子半径 50.0/2=25.0`），从字面上就分得清
谁是谁，不会再出现把直径当半径读的情况。

实现：ctypes 直接调用系统 gdiplus.dll 画线与写中文，不依赖第三方库 ——
Fusion 自带 Python 没有 pip，且每次更新会整包替换其 Python 目录，
装进去的库活不过一次升级。

对外接口：
    render(params, out_path, width=None, height=None) -> bool
    layout(params, width=None, height=H_DEFAULT) -> dict
params 为 Fusion 内部单位（cm）的参数字典，键与主模块 DEFAULTS 一致。
"""

import ctypes
import math
from ctypes import (POINTER, Structure, byref, c_float, c_int, c_ubyte,
                    c_uint, c_uint16, c_uint32, c_ulonglong, c_void_p,
                    c_wchar_p)

# ----------------------------------------------------------------- 常量 ---

W_DEFAULT = 280
H_DEFAULT = 262

_FS = 9.0                # 参数标注字号
_FS_NOTE = 8.0           # 右下角口径说明字号
_FS_PT = 8.5             # 轴线上点号字号
_FS_TITLE = 10.5         # 标题字号
_TITLE_Y = 5.0           # 标题文字顶部 y

_EDGE = 8.0              # 画布左右边缘留白
_GAP_AXIS = 16.0         # 左侧文字右端 -> 轴线
_GAP_RGTXT = 12.0        # 图形右缘 -> 右侧文字左端
_W_MIN, _W_MAX = 200, 430
_S_STEP = 10.0           # 画布宽度量化步长，避免改参数时宽度连续抖动
_S_MIN = 0.05            # 比例下限（极端参数下兜底，避免除零/负值）

_F_TOP = 0.100           # 图形可用区上边界（上方是标题）
_F_BOT = 0.860           # 图形可用区下边界（下方是半径尺寸线）
_EDGE_PAD = 6.0          # 底部尺寸文字到画布下边缘的余量

_PIXEL_FORMAT_32BPP_ARGB = 0x0026200A
_OK = 0

_SMOOTH_ANTIALIAS = 4          # SmoothingModeAntiAlias
_TEXT_ANTIALIAS_GRIDFIT = 3    # TextRenderingHintAntiAliasGridFit
_SF_NOWRAP = 0x1000
_SF_NOCLIP = 0x4000
_UNIT_PIXEL = 2

C_BODY = 0xFF1C509E      # 罐体轮廓 深蓝
C_LID = 0xFF1C8256       # 盖子 绿
C_CAV = 0xFF828A94       # 内腔 虚线灰
C_AXIS = 0xFFB4B4B4      # 回转轴线
C_TXT = 0xFF2D2D2D       # 标题
C_DIM = 0xFFC64228       # 轴线上的点
C_V = 0xFF1F4E79         # 垂直类参数标注（深蓝）
C_H = 0xFF9E2B1F         # 水平类参数标注（深红）

_LW = 2.0                # 主轮廓线宽
_LW_CAV = 1.2            # 内腔虚线线宽
_DASH_ON = 4.0           # 虚线段长
_DASH_OFF = 4.0          # 虚线间隔
# 点划线（回转轴线专用）：长划 - 空 - 点 - 空
_AD_SEG = 11.0
_AD_GAP = 3.0
_AD_DOT = 1.5

# 轴线上点号的标注半径（mm），纯排版用
_LABEL_OFF = 13.0        # 点号到轴线的水平距离（px）


# ------------------------------------------------------------- GDI+ 绑定 ---

class _StartupInput(Structure):
    _fields_ = [('GdiplusVersion', c_uint32),
                ('DebugEventCallback', c_void_p),
                ('SuppressBackgroundThread', c_int),
                ('SuppressExternalCodecs', c_int)]


class _RectF(Structure):
    _fields_ = [('X', c_float), ('Y', c_float),
                ('Width', c_float), ('Height', c_float)]


class _PointF(Structure):
    _fields_ = [('X', c_float), ('Y', c_float)]


class _Guid(Structure):
    _fields_ = [('Data1', c_uint32), ('Data2', c_uint16),
                ('Data3', c_uint16), ('Data4', c_ubyte * 8)]


# PNG 编码器 CLSID {557CF406-1A04-11D3-9A73-0000F81EF32E}
_PNG_CLSID = _Guid(0x557CF406, 0x1A04, 0x11D3,
                   (c_ubyte * 8)(0x9A, 0x73, 0x00, 0x00, 0xF8, 0x1E, 0xF3, 0x2E))


class _Api(object):
    """GDI+ 平面 API。每次模块加载都重新取函数对象并重设 argtypes ——
    ctypes 按 DLL 缓存函数对象，argtypes 里存的是 Structure 类的引用，
    插件 Stop/Run 后新模块产生新类，沿用旧绑定会抛参数类型错误。"""

    def __init__(self):
        lib = ctypes.WinDLL('gdiplus.dll')
        P, I, F, U, W = c_void_p, c_int, c_float, c_uint, c_wchar_p

        def b(name, res, *args):
            fn = getattr(lib, name)
            fn.restype = res
            fn.argtypes = list(args)
            return fn

        self.startup = b('GdiplusStartup', I, POINTER(c_ulonglong),
                         POINTER(_StartupInput), P)
        self.create_bitmap = b('GdipCreateBitmapFromScan0', I,
                               I, I, I, I, P, POINTER(P))
        self.dispose_image = b('GdipDisposeImage', I, P)
        self.get_graphics = b('GdipGetImageGraphicsContext', I, P, POINTER(P))
        self.del_graphics = b('GdipDeleteGraphics', I, P)
        self.save_image = b('GdipSaveImageToFile', I, P, W, P, P)

        self.set_smoothing = b('GdipSetSmoothingMode', I, P, I)
        self.set_text_hint = b('GdipSetTextRenderingHint', I, P, I)
        self.clear = b('GdipGraphicsClear', I, P, U)

        self.new_brush = b('GdipCreateSolidFill', I, U, POINTER(P))
        self.del_brush = b('GdipDeleteBrush', I, P)
        self.new_pen = b('GdipCreatePen1', I, U, F, I, POINTER(P))
        self.del_pen = b('GdipDeletePen', I, P)
        self.set_pen_dash = b('GdipSetPenDashStyle', I, P, I)

        self.draw_line = b('GdipDrawLine', I, P, P, F, F, F, F)
        # 注意：这里**只能**用 GdipDrawLines（折线，不闭合）。
        # GdipDrawPolygon 会无条件把最后一个顶点连回第一个顶点画一条闭合边，
        # 而剖面轮廓本来就是开放折线 —— 用它会凭空多出一根斜线
        # （曾经就是它把"颈外壁顶→罐底外缘"连起来，整个罐子看着成了歪梯形）。
        self.draw_lines = b('GdipDrawLines', I, P, P, POINTER(_PointF), I)
        self.fill_poly = b('GdipFillPolygon', I, P, P, POINTER(_PointF), I, I)
        self.fill_ellipse = b('GdipFillEllipse', I, P, P, F, F, F, F)

        self.new_family = b('GdipCreateFontFamilyFromName', I, W, P, POINTER(P))
        self.new_font = b('GdipCreateFont', I, P, F, I, I, POINTER(P))
        self.new_fmt = b('GdipCreateStringFormat', I, I, c_uint16, POINTER(P))
        self.fmt_flags = b('GdipSetStringFormatFlags', I, P, I)
        self.draw_text = b('GdipDrawString', I, P, W, I, P, POINTER(_RectF),
                           P, P)
        self.measure_text = b('GdipMeasureString', I, P, W, I, P,
                              POINTER(_RectF), P, POINTER(_RectF),
                              POINTER(I), POINTER(I))


_G = None
_TOKEN = c_ulonglong(0)
_FAMILY = None
_FONTS = {}
_FMT = None


def _load():
    """初始化 GDI+（进程内一次）。非 Windows 或库不可用时返回 False。"""
    global _G, _FAMILY, _FMT
    if _G is not None:
        return True
    try:
        api = _Api()
        si = _StartupInput()
        si.GdiplusVersion = 1
        if api.startup(byref(_TOKEN), byref(si), None) != _OK:
            return False
        fam = c_void_p()
        for name in ('Microsoft YaHei UI', 'Microsoft YaHei', 'SimHei', 'SimSun'):
            if api.new_family(name, None, byref(fam)) == _OK and fam:
                break
            fam = c_void_p()
        if not fam:
            return False
        _FAMILY = fam
        fmt = c_void_p()
        if api.new_fmt(0, 0, byref(fmt)) != _OK:
            return False
        api.fmt_flags(fmt, _SF_NOWRAP | _SF_NOCLIP)
        _FMT = fmt
        _G = api
        return True
    except Exception:
        _G = None
        return False


def _font(size, bold=False):
    key = (round(float(size), 1), bool(bold))
    if key in _FONTS:
        return _FONTS[key]
    f = c_void_p()
    if _G.new_font(_FAMILY, c_float(key[0]), 1 if bold else 0,
                   _UNIT_PIXEL, byref(f)) != _OK:
        f = None
    _FONTS[key] = f
    return f


# ------------------------------------------------------------ 绘图工具层 ---

def _ptarr(pts):
    arr = (_PointF * len(pts))()
    for i, (x, y) in enumerate(pts):
        arr[i].X = c_float(x)
        arr[i].Y = c_float(y)
    return arr


class _Ctx(object):
    def __init__(self, gfx):
        self.gfx = gfx
        self._brushes = {}
        self._pens = {}

    def _brush(self, argb):
        b = self._brushes.get(argb)
        if b is None:
            b = c_void_p()
            if _G.new_brush(argb, byref(b)) != _OK:
                b = None
            self._brushes[argb] = b
        return b

    def _pen(self, argb, width=1.0):
        key = (argb, round(float(width), 2))
        p = self._pens.get(key)
        if p is None:
            p = c_void_p()
            if _G.new_pen(argb, c_float(key[1]), _UNIT_PIXEL, byref(p)) != _OK:
                p = None
            self._pens[key] = p
        return p

    def release(self):
        for p in self._brushes.values():
            if p:
                _G.del_brush(p)
        for p in self._pens.values():
            if p:
                _G.del_pen(p)
        self._brushes.clear()
        self._pens.clear()

    # ---- 图元 ----
    def line(self, x1, y1, x2, y2, argb, width=1.0):
        _G.draw_line(self.gfx, self._pen(argb, width),
                     c_float(x1), c_float(y1), c_float(x2), c_float(y2))

    def chain(self, pts, argb, width=1.0):
        """画**开放**折线（相邻顶点依次相连，首尾不闭合）。

        剖面轮廓是开放折线，绝不能用 GdipDrawPolygon —— 它会把末点连回首点。
        """
        if len(pts) < 2:
            return
        _G.draw_lines(self.gfx, self._pen(argb, width),
                      _ptarr(pts), len(pts))

    def tri(self, pts, argb):
        _G.fill_poly(self.gfx, self._brush(argb), _ptarr(pts), len(pts), 0)

    def dot(self, x, y, argb, r=1.8):
        _G.fill_ellipse(self.gfx, self._brush(argb), c_float(x - r),
                        c_float(y - r), c_float(2 * r), c_float(2 * r))

    # ---- 文字 ----
    def measure(self, s, size, bold=False):
        font = _font(size, bold)
        if not font:
            return 0.0
        box = _RectF()
        layout = _RectF(0.0, 0.0, 2000.0, 2000.0)
        if _G.measure_text(self.gfx, s, -1, font, byref(layout), _FMT,
                           byref(box), None, None) != _OK:
            return 0.0
        return float(box.Width)

    def text(self, s, x, y, argb, size=11.5, bold=False, align='left'):
        """(x, y) 为文本顶部左端；align 决定 x 是左/中/右基准。"""
        font = _font(size, bold)
        if not font:
            return 0.0
        w = self.measure(s, size, bold)
        if align == 'center':
            x = x - w / 2.0
        elif align == 'right':
            x = x - w
        box = _RectF(c_float(x), c_float(y), c_float(max(w, 1.0)),
                     c_float(size + 8))
        _G.draw_text(self.gfx, s, -1, font, byref(box), _FMT, self._brush(argb))
        return w


# ------------------------------------------------------------- 几何换算 ---

def _num(p, key, default=0.0):
    try:
        v = p[key]
    except Exception:
        try:
            v = p.get(key, default)
        except Exception:
            return float(default)
    try:
        return float(v)
    except Exception:
        return float(default)


def _mm(cm):
    return cm * 10.0


def _s(v, nd=1):
    return ('%.' + str(nd) + 'f') % v


def _dia(v):
    """直径参数 v -> 标注文本 "v/2=v÷2"。

    界面上给的是直径，图上画/标的却是半径，写成这种形式后谁都读不错。
    """
    return '%s/2=%s' % (_s(v), _s(v / 2.0))


_FULL_PUNCT = set(u'“”‘’—–·×÷≈°±Ø')


def _text_w(s, size):
    """估算字符串像素宽度：CJK/全角标点按 1.0 em，其余按 0.56 em。"""
    w = 0.0
    for ch in s:
        full = ord(ch) > 0x2E80 or ch in _FULL_PUNCT
        w += size * (1.0 if full else 0.56)
    return w


def layout(params, width=None, height=H_DEFAULT, compact=False):
    """参数(cm) -> 画布布局（内部坐标一律 mm）。

    投影严格等比：剖面形状与三维模型的宽高比一致，不会被拉歪。
    纵向固定填满可用区，横向由"左侧文字宽 + 图形宽 + 右侧文字宽"反算并
    量化到 10px 步长；若超出宽度上限，则压缩比例（形状仍等比）以保住文字。

    compact 为历史遗留形参（当年"图左参数右"并排方案的紧凑档），已废弃，
    保留只是让旧调用方不炸。
    """
    jar_d = _mm(max(_num(params, 'jar_diameter', 8.0), 0.01))
    jar_h = _mm(max(_num(params, 'jar_height', 8.5), 0.01))
    wall = _mm(max(_num(params, 'wall_thickness', 0.2), 0.0))
    base = _mm(max(_num(params, 'base_thickness', 0.2), 0.0))
    neck_d = _mm(max(_num(params, 'neck_diameter', 7.46), 0.01))
    neck_h = _mm(max(_num(params, 'neck_height', 1.0), 0.01))
    trans = _mm(max(_num(params, 'transition_height', 0.5), 0.01))
    neck_wall = _mm(max(_num(params, 'neck_wall_thickness', 0.2), 0.0))
    lid_d = _mm(max(_num(params, 'lid_diameter', 8.0), 0.01))
    lid_h = _mm(max(_num(params, 'lid_height', 1.2), 0.01))
    clear = _mm(max(_num(params, 'lid_clearance', 0.12), 0.0))
    lid_depth = _mm(max(_num(params, 'lid_cavity_depth', 1.0), 0.0))
    lid_cav_d = neck_d + 2.0 * clear         # 盖子内腔直径（派生量）

    # 与建模一致的半径
    r_body = jar_d / 2.0
    r_cav = max(jar_d - 2.0 * wall, 0.0) / 2.0
    r_neck = neck_d / 2.0
    r_nb = max(neck_d - 2.0 * neck_wall, 0.0) / 2.0
    r_lid = lid_d / 2.0
    r_lidcav = lid_cav_d / 2.0

    # 轴线上 7 个点的高度（自罐底面起算）
    p4 = jar_h + trans
    pts = [0.0, base, jar_h, p4, p4 + neck_h, p4 + lid_depth, p4 + lid_h]
    h_max = max(max(pts), 1.0)

    # 第一组 7 条横线的长度（半径）
    lens = [r_body, r_cav, r_cav, r_nb, r_nb, r_lidcav, r_lid]
    r_out = max(r_body, r_cav, r_neck, r_nb, r_lid, r_lidcav, 0.5)

    mm = dict(jar_d=jar_d, jar_h=jar_h, wall=wall, base=base,
              neck_d=neck_d, neck_h=neck_h, trans=trans,
              neck_wall=neck_wall, lid_d=lid_d, lid_h=lid_h,
              clear=clear, lid_depth=lid_depth, lid_cav_d=lid_cav_d)

    # ---- 标注清单：(名称, 值文本, 锚点(mm 坐标)) ----
    # 直径类参数一律写成 "直径/2=半径"
    left_labels = [
        (u'主体高度', _s(jar_h), (0.0, jar_h * 0.5)),
        (u'过渡高度', _s(trans), (0.0, jar_h + trans * 0.5)),
        (u'直颈高度', _s(neck_h), (0.0, p4 + neck_h * 0.5)),
        (u'内腔底厚', _s(base), (0.0, base * 0.5)),
    ]
    right_labels = [
        (u'盖子半径', _dia(lid_d), (r_lid, pts[6])),
        (u'盖子内腔半径', _dia(lid_cav_d), (r_lidcav, pts[5])),
        (u'盖子高度', _s(lid_h), (r_lid, p4 + lid_h * 0.5)),
        (u'盖子内腔深度', _s(lid_depth), (r_lidcav, p4 + lid_depth * 0.5)),
        (u'单边间隙', _s(clear), ((r_neck + r_lidcav) / 2.0, pts[5])),
        (u'颈部半径', _dia(neck_d), (r_neck, pts[4])),
        (u'颈部壁厚', _s(neck_wall), ((r_nb + r_neck) / 2.0, pts[4] - 2.0)),
        (u'罐体壁厚', _s(wall), ((r_cav + r_body) / 2.0, jar_h * 0.5)),
    ]
    notes = [u'半径 = 输入直径 ÷ 2', u'直径类参数标 “直径/2”']

    wl = max(_text_w('%s %s' % (t, v), _FS) for t, v, _a in left_labels)
    wr = max(max(_text_w('%s %s' % (t, v), _FS)
                 for t, v, _a in right_labels),
             max(_text_w(n, _FS_NOTE) for n in notes))

    y_top = round(height * _F_TOP)
    y_bot = round(height * _F_BOT)
    s = (y_bot - y_top) / h_max

    # 底部尺寸线与文字必须完整落在画布内
    need = y_bot + 14.0 + _FS + _EDGE_PAD - height
    if need > 0:
        y_bot -= need
        s = (y_bot - y_top) / h_max

    x_l_txt = _EDGE + wl
    x_axis = x_l_txt + _GAP_AXIS
    ideal = x_axis + r_out * s + _GAP_RGTXT + wr + _EDGE

    if width is None:
        cw = int(math.ceil(min(max(ideal, float(_W_MIN)), float(_W_MAX))
                           / _S_STEP) * _S_STEP)
    else:
        cw = int(width)
    # 宽度不够时压缩比例（形状仍等比），保证文字绝不被右边界裁掉
    s = min(s, max((cw - _EDGE - wr - _GAP_RGTXT - x_axis) / r_out, _S_MIN))
    x_r_txt = x_axis + r_out * s + _GAP_RGTXT

    def px(r, h=0.0):
        """半径 r / 高度 h（mm）-> 画布像素。"""
        return x_axis + r * s, y_bot - h * s

    return {
        'mm': mm,
        'r': dict(body=r_body, cav=r_cav, neck=r_neck, nb=r_nb, lid=r_lid,
                  lidcav=r_lidcav),
        'pts': pts, 'lens': lens,
        'left_labels': left_labels, 'right_labels': right_labels,
        'notes': notes,
        'px': px, 'x_axis': float(x_axis),
        'x_l_txt': float(x_l_txt), 'x_r_txt': float(x_r_txt),
        'y_top': float(y_top), 'y_bot': float(y_bot),
        's': s, 'cw': cw, 'ch': int(height), 'fs': _FS,
    }


# --------------------------------------------------------------- 绘制 ---

def _dline(c, x1, y1, x2, y2, argb, width=1.0):
    """手绘虚线：GDI+ 没有导出可自定义划线的接口，直接按 4/4 分段。"""
    dx, dy = x2 - x1, y2 - y1
    length = (dx * dx + dy * dy) ** 0.5
    if length <= 0:
        return
    st = 0.0
    while st < length:
        en = min(st + _DASH_ON, length)
        c.line(x1 + dx * st / length, y1 + dy * st / length,
               x1 + dx * en / length, y1 + dy * en / length, argb, width)
        st += _DASH_ON + _DASH_OFF


def _dashdot(c, x1, y1, x2, y2, argb, width=1.0):
    """点划线（长划 - 空 - 点 - 空）：回转轴线专用。

    轴线**必须**和"内腔虚线"用不同线型：两者都画成等长虚线时，左侧那条
    贯穿全图的长线看着就像第二条内腔线，容易被当成"多画了一根线"。
    标准制图里中心线/轴线本就是点划线。
    """
    dx, dy = x2 - x1, y2 - y1
    length = (dx * dx + dy * dy) ** 0.5
    if length <= 0:
        return
    st = 0.0
    while st < length:
        for seg in (_AD_SEG, _AD_DOT):
            en = min(st + seg, length)
            if en > st:
                c.line(x1 + dx * st / length, y1 + dy * st / length,
                       x1 + dx * en / length, y1 + dy * en / length,
                       argb, width)
            st = en + _AD_GAP
            if st >= length:
                break


def _title(c, L):
    c.text(u'储物罐半剖面（等比 · mm）', L['cw'] / 2.0, 5.0, C_TXT,
           _FS_TITLE, bold=True, align='center')


def _axis(c, L):
    """回转轴线：点划线，上端略高于盖顶、下端伸到罐底下方。"""
    _dashdot(c, L['x_axis'], L['y_bot'] + 12, L['x_axis'],
             L['y_top'] - 6, C_AXIS, 1.0)


def _point_label_tops(L):
    """轴线上 7 个点号的纵向位置（顺序与 L['pts'] 一致）。

    两件事必须保证：点号之间不重叠、点号不侵入标题行。
    P1/P2 只差一个底厚、P5/P6/P7 挤在罐口附近，硬贴会叠成一团；
    而顶部又正好是标题占的地方（点号在轴线左侧，x 上和标题是有重叠的）。
    所以先自下而上避让，若最上面那个号被顶进标题区，就改成自上而下重排 ——
    宁可让顶部这几个号往下让一让。
    """
    gap = _FS_PT + 1.5
    tops = [L['px'](0.0, h)[1] - _FS_PT for h in L['pts']]
    for i in range(1, len(tops)):
        if tops[i] > tops[i - 1] - gap:
            tops[i] = tops[i - 1] - gap
    limit = _TITLE_Y + _FS_TITLE + 8.0
    if tops and tops[-1] < limit:
        tops[-1] = limit
        for i in range(len(tops) - 2, -1, -1):
            if tops[i] < tops[i + 1] + gap:
                tops[i] = tops[i + 1] + gap
    return tops


def _points(c, L):
    """轴线上的 7 个点：红点 + 点号。"""
    px = L['px']
    for i, (h, ty) in enumerate(zip(L['pts'], _point_label_tops(L))):
        _x, y = px(0.0, h)
        c.dot(L['x_axis'], y, C_DIM, 2.4)
        c.text(str(i + 1), L['x_axis'] - _LABEL_OFF, ty,
               C_DIM, _FS_PT, bold=True)


def _levels(c, L):
    """第一组：每个点向右侧画横线，长度 = 该处半径。返回各线末端坐标。"""
    px, ends = L['px'], []
    for i, (h, ln) in enumerate(zip(L['pts'], L['lens'])):
        ex, ey = px(ln, h)
        ends.append((ex, ey))
        # 罐体部分用深蓝，盖子部分（H6/H7）用绿
        c.line(*px(0.0, h), ex, ey, C_LID if i >= 5 else C_BODY, _LW)
    return ends


def _inner(c, L, ends):
    """内轮廓：H2末→H3末（内腔壁）、→H4末（内腔过渡）、→H5末（颈部内孔）。"""
    for a, b in ((1, 2), (2, 3), (3, 4)):
        _dline(c, ends[a][0], ends[a][1], ends[b][0], ends[b][1],
               C_CAV, _LW_CAV)


def _outer(c, L, ends):
    """外轮廓：H1末 → (罐体半径,P2) → (罐体半径,P3) → (颈部半径,P4) → (颈部半径,P5)。

    这条链就是规范里的「第二组横线端点与第一组第 1 条横线终点一一相连」；
    第二组那 4 条横线本身已按用户要求隐藏，只留端点当拐点。
    **必须是开放折线**（chain，不是 polygon），否则末尾会多一根闭合斜线。
    """
    px, r, pts = L['px'], L['r'], L['pts']
    c.chain([ends[0], px(r['body'], pts[1]), px(r['body'], pts[2]),
             px(r['neck'], pts[3]), px(r['neck'], pts[4])], C_BODY, _LW)


def _lid(c, L, ends):
    """盖子：H7末向下「盖子高度」、H6末向下「盖子内腔深度」，两终点相连。"""
    px, mm, pts = L['px'], L['mm'], L['pts']
    x7, y7 = ends[6]
    x6, y6 = ends[5]
    y_bot7 = px(0.0, pts[6] - mm['lid_h'])[1]
    y_bot6 = px(0.0, pts[5] - mm['lid_depth'])[1]
    c.line(x7, y7, x7, y_bot7, C_LID, _LW)          # 盖子外壁
    _dline(c, x6, y6, x6, y_bot6, C_CAV, _LW_CAV)    # 盖子内腔壁
    c.line(x7, y_bot7, x6, y_bot6, C_LID, _LW)       # 盖子底面


def _place(entries, gap):
    """标注避让：按锚点纵坐标排序后依次占行，必要时往下推，保证文字不重叠。

    entries: [(anchor(x, y), text, color)] -> [(anchor, text, color, slot_y)]
    """
    ordered = sorted(entries, key=lambda e: (e[0][1], e[0][0]))
    out, prev = [], None
    for anchor, text, color in ordered:
        y = anchor[1]
        if prev is not None and y < prev + gap:
            y = prev + gap
        out.append((anchor, text, color, y))
        prev = y
    return out


def _leader_left(c, anchor, text, color, slot, x_text, size=_FS):
    """锚点 -> 引线 -> 右对齐文字（文字在图形左侧）。"""
    ax, ay = anchor
    c.dot(ax, ay, color, 1.8)
    c.line(ax, ay, x_text + 8.0, slot + 5.0, color, 1.0)
    c.line(x_text + 8.0, slot + 5.0, x_text + 2.0, slot + 5.0, color, 1.0)
    c.text(text, x_text, slot, color, size, bold=True, align='right')


def _leader_right(c, anchor, text, color, slot, x_text, size=_FS):
    """锚点 -> 引线 -> 左对齐文字（文字在图形右侧）。"""
    ax, ay = anchor
    c.dot(ax, ay, color, 1.8)
    c.line(ax, ay, x_text - 8.0, slot + 5.0, color, 1.0)
    c.line(x_text - 8.0, slot + 5.0, x_text - 2.0, slot + 5.0, color, 1.0)
    c.text(text, x_text, slot, color, size, bold=True)


def _param_labels(c, L):
    """左右两组参数标注。返回右侧最后一个占位行的 y（供说明文字避让）。"""
    px, fs = L['px'], L['fs']
    gap = fs + 4.5

    left = [(px(r, h), u'%s %s' % (t, v), C_V)
            for t, v, (r, h) in L['left_labels']]
    for anchor, text, color, slot in _place(left, gap):
        _leader_left(c, anchor, text, color, slot, L['x_l_txt'], fs)

    last = 0.0
    right = [(px(r, h), u'%s %s' % (t, v), C_H)
             for t, v, (r, h) in L['right_labels']]
    for anchor, text, color, slot in _place(right, gap):
        _leader_right(c, anchor, text, color, slot, L['x_r_txt'], fs)
        last = max(last, slot)
    return last


def _notes(c, L, last_slot):
    """右下角的口径说明：文字本身已经写成 x/2，这里只是再点一句。"""
    y = max(last_slot + 17.0, L['y_bot'] - 62.0)
    for i, t in enumerate(L['notes']):
        c.text(t, L['x_r_txt'], y + i * 12.0, C_H, _FS_NOTE)


def _bottom_dim(c, L):
    """罐体半径：罐底下方双向箭头尺寸线（两端为轴线与外壁，量的是半径）。"""
    px, r = L['px'], L['r']
    xl, _ = px(0.0)
    xr, _ = px(r['body'])
    y = L['y_bot'] + 14.0
    c.line(xl + 2, y, xr - 2, y, C_H, 1.0)
    c.tri([(xl + 2, y), (xl + 7, y - 3), (xl + 7, y + 3)], C_H)
    c.tri([(xr - 2, y), (xr - 7, y - 3), (xr - 7, y + 3)], C_H)
    c.text(u'罐体半径 %s' % _dia(L['mm']['jar_d']), (xl + xr) / 2.0, y + 5,
           C_H, L['fs'], bold=True, align='center')


def _draw(gfx, L):
    c = _Ctx(gfx)
    try:
        _G.clear(gfx, 0xFFFFFFFF)
        _G.set_smoothing(gfx, _SMOOTH_ANTIALIAS)
        _G.set_text_hint(gfx, _TEXT_ANTIALIAS_GRIDFIT)
        _title(c, L)
        _axis(c, L)
        ends = _levels(c, L)
        _inner(c, L, ends)
        _outer(c, L, ends)
        _lid(c, L, ends)
        _points(c, L)
        last = _param_labels(c, L)
        _bottom_dim(c, L)
        _notes(c, L, last)
    finally:
        c.release()


# --------------------------------------------------------------- 入口 ---

# 最近一次 render 失败的原因。调用方（插件）可直接读它写进日志 ——
# render 对外只返回 True/False，不留原因的话排查只能靠猜。
LAST_ERROR = ''


def render(params, out_path, width=None, height=None, compact=False):
    """按参数绘制剖面示意图并写入 out_path（PNG）。成功返回 True。

    width 传 None 时画布宽度随内容自适应（高度固定）。
    compact 为历史遗留形参，现已废弃（同 layout）。
    任何异常（非 Windows、GDI+ 不可用、路径不可写）都返回 False 并记入
    LAST_ERROR，调用方据此保留上一张图，不影响参数面板本身。
    """
    global LAST_ERROR
    LAST_ERROR = ''
    height = int(height or H_DEFAULT)
    try:
        if not _load():
            LAST_ERROR = 'GDI+ 初始化失败（非 Windows 或 gdiplus.dll 不可用）'
            return False
        L = layout(params, width, height, compact)
        width = int(L['cw'])
        bmp = c_void_p()
        if _G.create_bitmap(width, height, 0, _PIXEL_FORMAT_32BPP_ARGB, None,
                            byref(bmp)) != _OK or not bmp:
            LAST_ERROR = 'CreateDIBSection 失败 (%dx%d)' % (width, height)
            return False
        try:
            gfx = c_void_p()
            if _G.get_graphics(bmp, byref(gfx)) != _OK or not gfx:
                LAST_ERROR = 'GetImageGraphicsContext 失败'
                return False
            try:
                _draw(gfx, L)
            finally:
                _G.del_graphics(gfx)
            if _G.save_image(bmp, out_path, byref(_PNG_CLSID), None) != _OK:
                LAST_ERROR = '保存 PNG 失败: %s' % out_path
                return False
            return True
        finally:
            _G.dispose_image(bmp)
    except Exception:
        import traceback as _tb
        LAST_ERROR = _tb.format_exc()
        return False
