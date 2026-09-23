# -*- coding: utf-8 -*-
"""储物罐自动生成器 (Storage Jar Generator) — Fusion 360 Add-in

在 Fusion 360 中通过"工具 > 脚本和加载项"加载后，出现"设计 > 储物罐生成器"命令。
运行后在当前设计文档中按用户参数自动生成：
  - Storage_Jar 组件：罐体（主体拉伸 -> 内腔切割 -> 外壁过渡放样 -> 直颈 -> 内腔过渡切割 -> 颈部内孔）
  - Jar_Lid  组件：盖子（外圆拉伸 -> 内腔切割）

本版本不含螺纹（后续可扩展）。
"""

import adsk.core
import adsk.fusion
import adsk.cam
import glob
import json
import os
import random
import sys
import tempfile
import time
import traceback

APP = None
UI = None
HANDLERS = []
_COMMAND_HANDLER_REGISTERED = False  # 防止重复注册 commandCreated handler

# 同目录模块 preview.py（参数驱动的剖面示意图渲染器）。
#
# **必须每次从磁盘重新加载，不能用 `import preview`**：
# Fusion 的 Python 解释器在整个 Fusion 会话期间常驻，模块一旦进过
# sys.modules，之后 Stop → Run 重载插件时 `import preview` 会直接命中缓存、
# 拿到旧的模块对象 —— 磁盘上改了渲染器，插件里跑的还是旧代码。
# （实测踩过：给 layout() 加了 compact 参数后，插件仍按旧签名调用，
#  TypeError 被 except 吞掉，每一帧都退回随包静态图，表现为"图上的数值
#  不再随参数变化"。）
_ADDIN_DIR = os.path.dirname(os.path.abspath(__file__))
if _ADDIN_DIR not in sys.path:
    sys.path.insert(0, _ADDIN_DIR)


def load_preview_module():
    """按文件路径重新执行 preview.py，返回新模块对象；不可用返回 None。

    每次调用都拿到磁盘上的最新代码，不依赖 sys.modules 缓存。
    """
    path = os.path.join(_ADDIN_DIR, 'preview.py')
    if not os.path.exists(path):
        return None
    try:
        import importlib.util
        name = 'sjg_preview'          # 独立名字，避免与别的模块撞车
        spec = importlib.util.spec_from_file_location(name, path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
        return mod
    except Exception:
        return None


def preview_source_info():
    """返回 preview.py 的 (是否可取, 摘要串)，用于写入构建日志核对版本。"""
    path = os.path.join(_ADDIN_DIR, 'preview.py')
    try:
        st = os.stat(path)
        return True, '%d bytes, mtime %s' % (
            st.st_size, time.strftime('%H:%M:%S', time.localtime(st.st_mtime)))
    except Exception:
        return False, 'stat 失败'


preview = load_preview_module()

COMMAND_ID = 'StorageJarGeneratorCommand'
COMMAND_NAME = '储物罐生成器'
COMMAND_DESCRIPTION = '按参数自动生成储物罐（罐体 + 盖子）'

# ---------------------------------------------------------------- 默认参数 ---
# 单位均为 cm（Fusion API 内部单位）
DEFAULTS = {
    # 罐体
    'jar_diameter': 8.0,          # 罐体外径
    'jar_height': 8.5,            # 主体高度
    'wall_thickness': 0.2,        # 壁厚（决定内腔直径）
    'base_thickness': 0.4,        # 内腔底部厚度
    'neck_diameter': 7.46,        # 颈部外径
    'neck_height': 1.0,           # 直颈高度
    'transition_height': 0.5,     # 过渡段高度
    'neck_wall_thickness': 0.2,   # 颈部壁厚（决定颈部内径）
    # 盖子
    'lid_diameter': 8.0,          # 盖子外径
    'lid_height': 1.3,            # 盖子高度
    'lid_clearance': 0.07,        # 盖子与颈部的单边间隙（决定内腔直径）
    # lid_cavity_diameter 为派生值：颈部外径 + 2*单边间隙，不再独立输入
    'lid_cavity_diameter': 7.6,   # 仅作 UI 初始占位，实际由公式计算
    'lid_cavity_depth': 1.0,      # 盖子内腔深度
}

PARAM_LABELS = {
    'jar_diameter': '罐体外径',
    'jar_height': '主体高度',
    'wall_thickness': '壁厚',
    'base_thickness': '内腔底部厚度',
    'neck_diameter': '颈部外径',
    'neck_height': '直颈高度',
    'transition_height': '过渡段高度',
    'neck_wall_thickness': '颈部壁厚',
    'lid_diameter': '盖子外径',
    'lid_height': '盖子高度',
    'lid_clearance': '单边间隙',
    'lid_cavity_diameter': '盖子内腔直径',
    'lid_cavity_depth': '盖子内腔深度',
}

# 通俗说明：用 tooltipDescription 显示在参数悬停提示里，
# 帮用户理解"这个参数对应罐子哪个部位、影响什么"
PARAM_DESC = {
    'jar_diameter':   '罐身圆柱部分最宽处的直径。盖子外径默认与它一致。',
    'jar_height':     '罐身圆柱部分的高度（不含盖子和颈部）。',
    'wall_thickness': '罐身侧壁厚度。决定罐身内部能装多少空间。',
    'base_thickness': '罐底壁厚：从罐底面到内腔底面的距离。',
    'neck_diameter':  '颈部（瓶口）外径。盖子内腔会略大于它。',
    'neck_height':    '直颈（瓶口圆柱段）的高度。',
    'transition_height': '罐身顶部到颈部之间"放样过渡"的高度。建议 ≥ 罐身与颈部半径差。',
    'neck_wall_thickness': '颈部侧壁的厚度。决定颈孔能多粗。',
    'lid_diameter':   '盖子外径。默认与罐体外径相同，可独立调整。',
    'lid_height':     '盖子总高（从盖顶到盖底面）。',
    'lid_clearance':  '盖子内腔与颈部外径之间的单边空隙，决定合盖松紧。',
    'lid_cavity_depth': '盖子内腔（凹槽）深度，决定盖子套住颈部多深。',
    'lid_cavity_diameter': '由 颈部外径 + 2×单边间隙 自动算出，不可编辑。',
}

GROUP_ORDER = [
    # (id, 显示名, 参数键列表) —— id 必须是 ASCII，显示名可为中文
    ('body_group', '罐身',
     ['jar_diameter', 'jar_height', 'wall_thickness', 'base_thickness']),
    ('neck_group', '颈部与过渡',
     ['neck_diameter', 'transition_height', 'neck_height', 'neck_wall_thickness']),
    ('lid_group', '盖子',
     ['lid_diameter', 'lid_height', 'lid_clearance',
      'lid_cavity_diameter', 'lid_cavity_depth']),
]

# 预览图画布高度：它是"参数区上方的一张示意图"，太高会把下面的参数挤出
# 可视范围。宽度不写死，由渲染器按当前几何与标注文字自适应（量化到 10px）。
_PREVIEW_H = 262


# ---------------------------------------------------------------- 持久化 ----

def _settings_path():
    """上次用过的参数保存路径：优先用 Fusion 自带 dataDirectory，失败回退 APPDATA。"""
    base = None
    try:
        base = adsk.core.Application.get().dataDirectory
    except Exception:
        base = None
    if not base:
        base = os.environ.get('APPDATA') or os.path.expanduser('~')
    d = os.path.join(base, 'StorageJarGenerator')
    try:
        os.makedirs(d, exist_ok=True)
    except Exception:
        pass
    return os.path.join(d, 'settings.json')


def load_last_params():
    """读取上次保存的参数（cm）。失败/不存在/字段不全则返回空 dict。"""
    try:
        with open(_settings_path(), encoding='utf-8') as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return {}
        return {k: float(data[k]) for k in DEFAULTS
                if k != 'lid_cavity_diameter' and k in data}
    except Exception:
        return {}


def save_last_params(params):
    """把当前参数保存到 settings.json，下一次打开对话框时自动回填。"""
    try:
        out = {k: float(v) for k, v in params.items()
               if k in DEFAULTS and k != 'lid_cavity_diameter'}
        with open(_settings_path(), 'w', encoding='utf-8') as f:
            json.dump(out, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


# ------------------------------------------------------------ 实时预览图 ---
# 预览图每次重绘都写一个新文件名：Fusion 会按文件路径缓存图片，换名才能
# 让对话框真正重新加载。只保留最近几张，命令关闭/插件卸载时清空。
#
# 血泪坑：光靠递增序号**不够**。插件重载时主模块被重新执行，_PREVIEW 重建、
# seq 归零，于是每次 Run 都从 preview_0001.png 重新开始 —— 与上一次会话
# 完全同名，Fusion 命中旧缓存，对话框里显示的仍是修改前的图（表现为
# "代码明明改了、重载后图还是旧画法"）。所以文件名的前缀必须每次 Run 都不同。

_PREVIEW = {'dir': None, 'seq': 0, 'tag': '', 'last_key': None, 'img': None,
            'height': None, 'size': None, 'ctrls': {}}


def _new_preview_tag():
    """为本次 Run 生成唯一的文件名前缀（时间戳 + 随机数，双保险）。

    调用方是 run()：每次插件 Run 都换一批全新路径，Fusion 的图片缓存
    无从命中；同一秒内连续 Run 两次也不会撞名。
    """
    tag = '%s%03d' % (time.strftime('%m%d%H%M%S'), random.randint(0, 999))
    _PREVIEW['tag'] = tag
    _PREVIEW['seq'] = 0
    return tag


def _preview_dir():
    d = _PREVIEW.get('dir')
    if d:
        return d
    d = os.path.join(tempfile.gettempdir(), 'StorageJarGenerator_preview')
    try:
        os.makedirs(d, exist_ok=True)
    except Exception:
        d = tempfile.gettempdir()
    _PREVIEW['dir'] = d
    return d


def _next_preview_path():
    # tag 缺失就当场补一个 —— 绝不允许退回"只有序号"的文件名，
    # 那正是会撞上历史同名文件、命中 Fusion 图片缓存的写法。
    tag = _PREVIEW.get('tag') or _new_preview_tag()
    _PREVIEW['seq'] = int(_PREVIEW.get('seq', 0)) + 1
    return os.path.join(_preview_dir(),
                        'preview_%s_%04d.png' % (tag, _PREVIEW['seq']))


def _cleanup_preview(keep=2):
    """删除多余的预览 PNG，避免临时目录堆积。"""
    try:
        files = sorted(glob.glob(os.path.join(_preview_dir(), 'preview_*.png')))
        for path in files[:-keep] if keep else files:
            try:
                os.remove(path)
            except Exception:
                pass
    except Exception:
        pass


def collect_params(inputs):
    """从对话框控件读取当前参数（cm），并算出派生值。

    优先用建控件时存下的引用：控件一旦被放进表格，inputs.itemById 未必
    还找得到（实测过按 id 查不到的情况），引用则一直有效。按 id 查找作为
    回退，最后的 DEFAULTS 兜底保证结构完整 —— 缺键会让刷新直接断掉。
    """
    params = {}
    ctrls = _PREVIEW.get('ctrls') or {}
    for key, ctl in ctrls.items():
        if key == 'lid_cavity_diameter':
            continue        # 派生值：只读文本框，无 value
        try:
            params[key] = float(ctl.value)
        except Exception:
            pass
    for _gid, _gname, keys in GROUP_ORDER:
        for key in keys:
            if key == 'lid_cavity_diameter' or key in params:
                continue
            inp = inputs.itemById(key)
            if inp is not None:
                try:
                    params[key] = float(inp.value)
                except Exception:
                    pass
    missing = [k for k in DEFAULTS
               if k != 'lid_cavity_diameter' and k not in params]
    if missing:
        _log_append('取参缺失 %s，用默认值补齐' % ','.join(missing))
    for key in missing:
        params[key] = DEFAULTS[key]
    # 盖子内腔直径 = 颈部外径 + 2×单边间隙（不依赖 UI 联动是否触发）
    params['lid_cavity_diameter'] = (
        params['neck_diameter'] + 2 * params['lid_clearance'])
    return params


def refresh_preview(inputs, force=False):
    """按当前输入重绘剖面示意图并刷新图片控件。参数没变则跳过。"""
    if preview is None:
        _log_append('preview 模块未加载，无法重绘')
        return False
    if inputs is None:
        return False
    img = inputs.itemById('preview')
    if img is None:
        # 控件被放进表格后按 id 查找万一失效，退回保存的引用
        img = _PREVIEW.get('img')
    if img is None:
        _log_append('找不到预览图片控件（itemById 与缓存引用都为空）')
        return False
    try:
        if not img.isValid:
            _log_append('预览图片控件已失效 (isValid=False)')
            return False
    except Exception:
        pass
    params = collect_params(inputs)
    key = tuple(sorted(params.items()))
    if not force and key == _PREVIEW.get('last_key'):
        return False
    path = _next_preview_path()
    if not preview.render(params, path, height=_PREVIEW.get('height')):
        _log_append('重绘失败: %s' % (getattr(preview, 'LAST_ERROR', '') or '未知'))
        return False
    try:
        img.imageFile = path
    except Exception:
        _log_append('设置 imageFile 失败: %s' % traceback.format_exc())
        return False
    _PREVIEW['last_key'] = key
    _cleanup_preview()
    return True


# -------------------------------------------------------- 对话框布局工具 ---

def _make_param_input(cmd_inputs, key, last):
    """创建单个参数控件。cmd_inputs 可以是主区域，也可以是分组/表格的子集合。

    lid_cavity_diameter 是派生值，用只读文本框呈现（无 value，由联动刷新）。
    """
    label = PARAM_LABELS[key]
    desc = PARAM_DESC.get(key, label)
    if key == 'lid_cavity_diameter':
        init_val = (last.get('neck_diameter', DEFAULTS['neck_diameter'])
                    + 2 * last.get('lid_clearance', DEFAULTS['lid_clearance']))
        ctl = cmd_inputs.addTextBoxCommandInput(
            key, label, '{:.2f} mm'.format(init_val * 10), 1, True)
    else:
        # unitType 用 'mm' 显示，createByReal 传 cm 内部值（Fusion 自动换算显示）
        ctl = cmd_inputs.addValueInput(
            key, label, 'mm',
            adsk.core.ValueInput.createByReal(last.get(key, DEFAULTS[key])))
    if ctl is not None:
        ctl.tooltip = label
        ctl.tooltipDescription = desc
        # 存下引用：刷新时按引用取参，不受"控件被放进表格后按 id 查不到"影响
        try:
            _PREVIEW['ctrls'][key] = ctl
        except Exception:
            pass
    return ctl


def _add_param_group(inputs, group_id, group_name, keys, last):
    """创建一个参数分组（含中文标签与 tooltip 说明）。"""
    group = inputs.addGroupCommandInput(group_id, group_name)
    for key in keys:
        _make_param_input(group.children, key, last)
    return group


# ------------------------------------------------------- 对话框构建日志 ----
# Fusion 的对话框在构造阶段拒绝某个控件时不会报错，界面只会"少一块"，
# 外部完全观察不到。所以把每一步的返回值写进 %TEMP% 日志，
# 出问题时可以直接看出是哪一个调用没被接受。

_BUILD_LOG = {'seq': 0, 'lines': []}
_LOG_STATE = {'n': 0}       # _log_append 的写入计数（上限保护）
_RELOAD_NOTE = {'text': ''}  # 最近一次 Run 时的渲染器加载情况，写进下一份 build.log


def _log_build(msg):
    try:
        _BUILD_LOG['lines'].append(str(msg))
    except Exception:
        pass


def _flush_build_log():
    """把本次对话框构建过程写入 build.log（覆盖，只保留最近一次）。"""
    try:
        _BUILD_LOG['seq'] += 1
        lines = list(_BUILD_LOG['lines'])
        with open(os.path.join(_preview_dir(), 'build.log'),
                  'w', encoding='utf-8') as f:
            f.write('=== build #%d  (%s) ===\n'
                    % (_BUILD_LOG['seq'], time.strftime('%Y-%m-%d %H:%M:%S')))
            f.write('\n'.join(lines) + '\n')
    except Exception:
        pass


def _log_append(msg):
    """把一条带时间戳的记录追加到 build.log。

    实时刷新、插件重载这些事件发生在对话框构建之外（_flush_build_log
    只在构建结束时跑），所以这里直接以追加模式落盘。日志量很小：
    只在失败或重载时写，并设总量上限防止事件风暴刷爆文件。
    """
    if _LOG_STATE['n'] >= 300:
        return
    _LOG_STATE['n'] += 1
    try:
        with open(os.path.join(_preview_dir(), 'build.log'),
                  'a', encoding='utf-8') as f:
            f.write('[%s] %s\n' % (time.strftime('%H:%M:%S'), msg))
    except Exception:
        pass


def _render_preview(last):
    """按上次参数渲染首帧。返回 (路径, (宽, 高))；渲染不可用返回 (None, None)。"""
    if preview is None:
        _log_build('preview 模块未加载（导入失败）')
        return None, None
    params = dict(DEFAULTS)
    params.update(last or {})
    params['lid_cavity_diameter'] = (params['neck_diameter']
                                     + 2 * params['lid_clearance'])
    _PREVIEW['last_key'] = None
    _PREVIEW['height'] = _PREVIEW_H
    path = _next_preview_path()
    try:
        L = preview.layout(params, height=_PREVIEW_H)
    except Exception:
        _log_build('布局计算失败: %s' % traceback.format_exc())
        return None, None
    if preview.render(params, path, height=_PREVIEW_H):
        _PREVIEW['last_key'] = tuple(sorted(params.items()))
        size = (L['cw'], L['ch'])
        _log_build('渲染首帧 OK -> %s (%dx%d px)'
                   % (os.path.basename(path), size[0], size[1]))
        return path, size
    _log_build('渲染首帧失败: %s'
               % (getattr(preview, 'LAST_ERROR', '') or '未知'))
    return None, None


def _create_preview_input(inputs, last):
    """创建预览图片控件。

    恒为全宽：实测"非全宽 + 无可见标签"的图片控件会退化成不可见，
    而全宽恰好就是"参数区上方一张图"想要的排版。
    图片名同样不能为空，否则没有可显示的标签，结果一样。
    """
    path, size = _render_preview(last)
    if path is None:
        static = os.path.join(_ADDIN_DIR, 'diagram.png')
        if not os.path.exists(static):
            _log_build('随包静态图 diagram.png 不存在')
            return None
        path = static
        size = None
        _log_build('回退到随包静态图 diagram.png')
    img = inputs.addImageCommandInput('preview', '剖面示意', path)
    _log_build('addImageCommandInput -> %s'
               % ('None(被拒绝)' if img is None else 'OK'))
    if img is None:
        return None
    try:
        img.isFullWidth = True
        _log_build('isFullWidth = True')
    except Exception:
        _log_build('设置 isFullWidth 失败: %s' % traceback.format_exc())
    img.tooltip = '剖面示意图'
    img.tooltipDescription = (
        '按当前参数实时绘制。箭头尺寸线一律量到轴线，所以标注都是半径；'
        '直径类参数写成「直径/2 = 半径」（如 50.0/2=25.0），不会和输入的直径看混。'
        '改任意参数这张图都会立即重画。')
    _PREVIEW['img'] = img
    _PREVIEW['size'] = size
    return img


def _build_stacked_layout(inputs, last):
    """版式：预览图在上、参数分组在下（单列堆叠）。

    Fusion 原生对话框只有"自上而下"这一种排布，唯一的网格控件
    TableCommandInput 又不支持跨行单元格（官方文档：rowSpan 恒为 0），
    所以"图在左列、参数在右列"做不出来 —— 详见下方 PARALLEL_LAYOUT_NOTE。
    """
    img = _create_preview_input(inputs, last)
    groups = []
    for group_id, group_name, keys in GROUP_ORDER:
        groups.append(_add_param_group(inputs, group_id, group_name, keys, last))
    return img, groups


# --------------------------------------------------- 为什么没有"左图右参数" ---
# 曾经写过一整版 _build_parallel_layout()：用 TableCommandInput 开两列，
# 右列逐行摆参数、左列放剖面图。它必然失败，实测记录（Fusion 2026）：
#   1. 图片跨行占满左列 -> RuntimeError: 3 : The new command input has
#      overlap with existing table cells.
#   2. 退让成只占 1 行（rowSpan=1）-> 同一个错，依旧被拒。
#   3. 官方文档对 rowSpan 的措辞是 "must always be 0"，即不支持跨行合并。
#   4. 想用 GroupCommandInput 给参数分组再入表 -> "unsupported command
#      input type"；选择类/按钮行同样不能入表。
# 结论：原生对话框只能自上而下单列排布，没有坐标/绝对定位/左右分栏 API，
# 唯一的网格控件又不给跨行 —— "图左参数右"在原生对话框里没有实现路径。
# 真要并排只能改用 HTML Palette 重写整个参数界面，代价远大于收益。
# 因此定格为：预览图在上、参数分组在下。


# ---------------------------------------------------------------- 通用工具 ---

def get_new_component(design, base_name, matrix=None):
    """在根组件下新建一个组件，名字冲突时自动加序号后缀。返回 (occurrence, component)。

    matrix: 可选的初始变换矩阵，在创建组件时烘焙进时间轴。
    注意：必须在创建时传入变换，而不是事后 `occ.transform = ...` ——
    事后赋值不会作为时间轴特征保存，后续 timelineGroups.add() 触发时间轴
    重放时会把变换重置为单位阵。
    """
    root = design.rootComponent
    existing = {occ.name for occ in root.allOccurrences}
    name = base_name
    i = 1
    while name in existing:
        i += 1
        name = '{}_{}'.format(base_name, i)
    if matrix is None:
        matrix = adsk.core.Matrix3D.create()
    occ = root.occurrences.addNewComponent(matrix)
    occ.component.name = name
    return occ, occ.component


def make_sketch(comp, plane, name):
    """在指定平面上新建草图。Fusion 默认自动计算，画完即可取 profile。"""
    sk = comp.sketches.add(plane)
    sk.name = name
    return sk


def add_circle(sketch, radius_cm, center=None):
    """画一个以原点（或指定点）为圆心的圆，返回其轮廓 profile。"""
    if center is None:
        center = adsk.core.Point3D.create(0, 0, 0)
    sketch.sketchCurves.sketchCircles.addByCenterRadius(center, radius_cm)
    return sketch.profiles.item(0)


def offset_plane(comp, base_plane, offset_cm, name):
    """按距离偏移一个平面，返回构造平面。"""
    planes = comp.constructionPlanes
    input = planes.createInput()
    input.setByOffset(base_plane, adsk.core.ValueInput.createByReal(offset_cm))
    plane = planes.add(input)
    plane.name = name
    return plane


def make_plane_from_base(comp, origin, normal, name):
    """按 平面原点+法向 在组件内创建对应构造平面。

    组件局部坐标 == 世界坐标（组件未应用变换）：
    直接把世界基准平面映射到组件自带的标准构造平面（XY/XZ/YZ），
    再沿法向偏移到 origin。避免 setByPlane/setByThreePoints 在
    参数化模式下的限制。法向朝下（z<0）时自动翻转，让罐体朝世界 +Z 立起。
    """
    z = normal.copy()
    z.normalize()
    if z.z < 0:  # 法向朝下 → 翻转，让罐体"立"起来
        z.scaleBy(-1)
    # 选组件内对应的标准构造平面
    if abs(z.z) > 0.9:          # 法向 ≈ Z → XY 平面
        base = comp.xYConstructionPlane
    elif abs(z.y) > 0.9:        # 法向 ≈ Y → XZ 平面
        base = comp.xZConstructionPlane
    else:                       # 法向 ≈ X → YZ 平面
        base = comp.yZConstructionPlane
    # 沿平面法向偏移，使平面通过 origin（offset = origin·z）
    offset = origin.x * z.x + origin.y * z.y + origin.z * z.z
    return offset_plane(comp, base, offset, name)


def extrude(comp, profile, distance_cm, operation, name):
    """把轮廓拉伸指定距离（正方向沿 Z），返回拉伸特征。

    注意：Cut/Intersection 操作默认会切割所有与特征相交的实体（包括其他组件的），
    必须显式设置 participantBodies 只包含当前组件的实体。
    """
    feats = comp.features
    distance = adsk.core.ValueInput.createByReal(distance_cm)
    if operation == adsk.fusion.FeatureOperations.CutFeatureOperation:
        ext_input = feats.extrudeFeatures.createInput(profile, operation)
        ext_input.setDistanceExtent(False, distance)
        ext_input.participantBodies = list(comp.bRepBodies)
        ext = feats.extrudeFeatures.add(ext_input)
    else:
        ext = feats.extrudeFeatures.addSimple(profile, distance, operation)
    ext.name = name
    return ext


def loft_between(comp, profile1, profile2, operation, name):
    """在两个轮廓之间放样，返回放样特征。

    同样，Cut 放样必须限定 participantBodies，否则会误切其他组件实体。
    """
    feats = comp.features
    loft_input = feats.loftFeatures.createInput(operation)
    loft_input.loftSections.add(profile1)
    loft_input.loftSections.add(profile2)
    loft_input.isSolid = True
    if operation == adsk.fusion.FeatureOperations.CutFeatureOperation:
        loft_input.participantBodies = list(comp.bRepBodies)
    loft = feats.loftFeatures.add(loft_input)
    loft.name = name
    return loft


def finish_sketch(sketch):
    """恢复草图自动计算。"""
    sketch.isComputeDeferred = False


# ---------------------------------------------------------------- 罐体建模 ---

def build_jar(comp, p, base_plane=None):
    """构建罐体组件。p 为参数 dict，长度单位 cm。

    base_plane=(origin, normal) 提供时，罐底平面 = 该平面（罐底中心=origin，
    罐体沿 normal 方向生长）；否则罐底在组件局部 XY 平面（沿局部 +Z）。
    草图直接建在基准平面上。

    罐体结构（Z 向上，原点在罐底中心）：
      0 ────────────── jar_height ─── +transition ─── +neck_height
      |  主体 Øjar   |  外壁放样过渡  |     直颈      |
      内腔从 base_thickness 到顶部；内腔上部通过放样过渡到颈部内径。
    """
    jar_d = p['jar_diameter']
    jar_h = p['jar_height']
    wall = p['wall_thickness']
    base = p['base_thickness']
    neck_d = p['neck_diameter']
    neck_h = p['neck_height']
    trans_h = p['transition_height']
    neck_wall = p['neck_wall_thickness']

    cavity_d = max(jar_d - 2 * wall, 0.1)          # 主内腔直径
    neck_inner_d = max(neck_d - 2 * neck_wall, 0.1)  # 颈部内径

    if base_plane is None:
        base_origin = adsk.core.Point3D.create(0, 0, 0)
        base_normal = adsk.core.Vector3D.create(0, 0, 1)
    else:
        base_origin, base_normal = base_plane
    origin = make_plane_from_base(comp, base_origin, base_normal, '罐底基准平面')

    # 1. 主体：基准平面画 Øjar_d 圆，沿法向拉伸 jar_h
    sk_body = make_sketch(comp, origin, '主体轮廓')
    body_prof = add_circle(sk_body, jar_d / 2.0)
    extrude(comp, body_prof, jar_h, adsk.fusion.FeatureOperations.JoinFeatureOperation,
            'Main_Body_Extrude')

    # 2. 主内腔切割：偏移平面 z=base，画 Øcavity_d，拉伸切割到顶部
    cavity_plane = offset_plane(comp, origin, base, '内腔底面')
    sk_cav = make_sketch(comp, cavity_plane, '内腔轮廓')
    cav_prof = add_circle(sk_cav, cavity_d / 2.0)
    extrude(comp, cav_prof, jar_h - base, adsk.fusion.FeatureOperations.CutFeatureOperation,
            'Main_Cavity_Cut')

    # 3. 外壁过渡放样：z=jar_h 画 Øjar_d，z=jar_h+trans 画 Øneck_d，Join 放样
    loft_start_plane = offset_plane(comp, origin, jar_h, '外壁放样起始')
    sk_ls = make_sketch(comp, loft_start_plane, '外壁放样起始轮廓')
    prof_ls = add_circle(sk_ls, jar_d / 2.0)

    loft_end_plane = offset_plane(comp, origin, jar_h + trans_h, '外壁放样结束')
    sk_le = make_sketch(comp, loft_end_plane, '外壁放样结束轮廓')
    prof_le = add_circle(sk_le, neck_d / 2.0)

    loft_between(comp, prof_ls, prof_le,
                 adsk.fusion.FeatureOperations.JoinFeatureOperation,
                 'Outer_Transition_Loft')

    # 4. 直颈：z=jar_h+trans 画 Øneck_d，拉伸 neck_h
    sk_neck = make_sketch(comp, loft_end_plane, '颈部轮廓')
    neck_prof = add_circle(sk_neck, neck_d / 2.0)
    extrude(comp, neck_prof, neck_h, adsk.fusion.FeatureOperations.JoinFeatureOperation,
            'Straight_Neck_Extrude')

    # 5. 内腔过渡切割：z=jar_h 画 Øcavity_d，z=jar_h+trans 画 Øneck_inner_d，Cut 放样
    sk_in_ls = make_sketch(comp, loft_start_plane, '内腔放样起始轮廓')
    prof_in_ls = add_circle(sk_in_ls, cavity_d / 2.0)

    inner_end_plane = offset_plane(comp, origin, jar_h + trans_h, '内腔放样结束')
    sk_in_le = make_sketch(comp, inner_end_plane, '内腔放样结束轮廓')
    prof_in_le = add_circle(sk_in_le, neck_inner_d / 2.0)

    loft_between(comp, prof_in_ls, prof_in_le,
                 adsk.fusion.FeatureOperations.CutFeatureOperation,
                 'Inner_Cavity_Transition_Cut')

    # 6. 颈部内孔：z=jar_h+trans 画 Øneck_inner_d，贯通切割直颈
    sk_bore = make_sketch(comp, inner_end_plane, '颈部内孔轮廓')
    bore_prof = add_circle(sk_bore, neck_inner_d / 2.0)
    extrude(comp, bore_prof, neck_h + 0.1, adsk.fusion.FeatureOperations.CutFeatureOperation,
            'Neck_Bore_Cut')

    return cavity_d, neck_inner_d


# ---------------------------------------------------------------- 盖子建模 ---

def build_lid(comp, p, base_plane=None):
    """构建盖子组件。base_plane 为盖子底面基准平面（罐口正上方）。

    盖子在 base_plane 上建模：底面中心=平面原点，内腔从底面沿法向
    向上切 cav_depth，开口朝下可套住罐口。
    """
    lid_d = p['lid_diameter']
    lid_h = p['lid_height']
    cav_d = p['lid_cavity_diameter']
    cav_depth = p['lid_cavity_depth']

    if base_plane is None:
        base_origin = adsk.core.Point3D.create(0, 0, 0)
        base_normal = adsk.core.Vector3D.create(0, 0, 1)
    else:
        base_origin, base_normal = base_plane
    origin = make_plane_from_base(comp, base_origin, base_normal, '盖子底面基准')

    # 1. 盖子外圆拉伸
    sk_outer = make_sketch(comp, origin, '盖子外轮廓')
    outer_prof = add_circle(sk_outer, lid_d / 2.0)
    finish_sketch(sk_outer)
    extrude(comp, outer_prof, lid_h, adsk.fusion.FeatureOperations.JoinFeatureOperation,
            'Lid_Outer_Extrude')

    # 2. 盖子内腔：从底面向上切 cav_depth，开口朝下可套住罐口
    if cav_depth > 0 and cav_depth < lid_h:
        sk_cav = make_sketch(comp, origin, '盖子内腔轮廓')
        cav_prof = add_circle(sk_cav, cav_d / 2.0)
        extrude(comp, cav_prof, cav_depth, adsk.fusion.FeatureOperations.CutFeatureOperation,
                'Lid_Cavity_Cut')


# ---------------------------------------------------------------- 主入口 ----

def plane_from_selection(entity):
    """从选择实体提取 (origin, normal)，均为世界坐标；非平面实体返回 None。"""
    if isinstance(entity, adsk.fusion.ConstructionPlane):
        # ConstructionPlane.geometry 是 Plane 或 PlaneDefinition，二者都有 origin/normal
        geom = entity.geometry
        try:
            return geom.origin, geom.normal
        except Exception:
            return None
    if isinstance(entity, adsk.fusion.BRepFace):
        surf = entity.geometry
        if isinstance(surf, adsk.core.Plane):
            return surf.origin, surf.normal
    return None


def generate_storage_jar(design, params, base_plane=None):
    """生成罐体和盖子两个组件。盖子默认悬停在罐口正上方（沿罐体轴向对齐颈部）。

    若 base_plane=(origin, normal) 提供，罐体生成在该平面上（罐底中心 = 平面原点，
    罐体沿平面法向生长）；否则生成在世界原点（沿 +Z）。
    草图直接建在所选基准平面上。
    所有新特征在时间轴上归入一个折叠的组。
    """
    timeline = design.timeline
    # Fusion 限制：只有在时间轴末尾（marker==count）时才允许创建组。
    # 若 marker 在中间，先临时移到末尾；成组后 marker 保持在末尾
    # （不能恢复原位置——恢复会让新特征落在 marker 之后而不生效、不显示）。
    if timeline.markerPosition != timeline.count:
        timeline.moveToEnd()
    count_before = timeline.count           # 记录生成前条目数

    # 基准平面（世界坐标）
    if base_plane is None:
        base_origin = adsk.core.Point3D.create(0, 0, 0)
        base_normal = adsk.core.Vector3D.create(0, 0, 1)
    else:
        base_origin, base_normal = base_plane

    # 盖子底面基准平面：罐底平面沿法向偏移 罐体总高 + 0.2cm 间隙
    jar_total_h = (params['jar_height'] + params['transition_height']
                   + params['neck_height'])
    lid_gap = 0.2
    lid_origin = base_origin.copy()
    lid_origin.translateBy(adsk.core.Vector3D.create(
        base_normal.x * (jar_total_h + lid_gap),
        base_normal.y * (jar_total_h + lid_gap),
        base_normal.z * (jar_total_h + lid_gap)))
    lid_plane = (lid_origin, base_normal)

    # 罐体：草图直接建在所选基准平面上
    jar_occ, jar_comp = get_new_component(design, 'Storage_Jar')
    build_jar(jar_comp, params, (base_origin, base_normal))

    # 盖子
    lid_occ, lid_comp = get_new_component(design, 'Jar_Lid')
    build_lid(lid_comp, params, lid_plane)

    # 将本次新增的时间轴条目归入一个折叠组（marker 已在末尾，可直接追加成组）
    count_after = timeline.count
    added = count_after - count_before
    if added > 0:
        start_idx = count_before
        end_idx = count_after - 1
        group = timeline.timelineGroups.add(start_idx, end_idx)
        group.isCollapsed = True

    # marker 保持在时间轴末尾，确保组内新特征生效并在视口显示。
    # （创建组后 Fusion 可能把 marker 挪到组前，需显式放回末尾。）
    try:
        timeline.markerPosition = timeline.count
    except Exception:
        pass

    return jar_occ, lid_occ


# ---------------------------------------------------------------- UI 事件 ----

class CommandCreatedHandler(adsk.core.CommandCreatedEventHandler):
    def __init__(self):
        super().__init__()

    def notify(self, args):
        _BUILD_LOG['lines'] = []
        _LOG_STATE['n'] = 0
        _PREVIEW['ctrls'] = {}       # 上一轮对话框的控件引用已失效
        if _RELOAD_NOTE.get('text'):
            _log_build(_RELOAD_NOTE['text'])
        try:
            cmd = args.command
            inputs = cmd.commandInputs

            # 上次用过的参数作为初始值；未保存过则用默认
            last = load_last_params()
            _log_build('载入上次参数: %s' % (','.join(sorted(last)) or '无'))

            # 版式：预览图在上、参数分组在下（原生对话框只支持单列堆叠，
            # 见 _build_stacked_layout 上方关于并排不可行的实测记录）
            img, _groups = _build_stacked_layout(inputs, last)
            _log_build('版式：单列堆叠，图片控件=%s'
                       % ('有' if img is not None else '无'))

            # 基准平面选择（可选）：选择类输入不能放进表格，留在下方
            plane_input = inputs.addSelectionInput(
                'base_plane', '基准平面', '选择罐体放置的基准平面（可留空，默认世界原点）')
            plane_input.addSelectionFilter('ConstructionPlanes')
            plane_input.addSelectionFilter('SolidFaces')
            plane_input.addSelectionFilter('SurfaceFaces')
            plane_input.tooltip = '罐体将生成到所选平面（可留空）'
            plane_input.tooltipDescription = '选择构造平面或实体的平面；留空则生成在世界原点'

            on_input_changed = CommandInputChangedHandler()
            cmd.inputChanged.add(on_input_changed)
            HANDLERS.append(on_input_changed)

            # 备份联动通道：validateInputs 在输入变化时必定被调用
            on_validate = CommandValidateInputsHandler()
            cmd.validateInputs.add(on_validate)
            HANDLERS.append(on_validate)

            on_destroy = CommandDestroyHandler()
            cmd.destroy.add(on_destroy)
            HANDLERS.append(on_destroy)

            on_execute = CommandExecuteHandler()
            cmd.execute.add(on_execute)
            HANDLERS.append(on_execute)
        except Exception:
            _log_build('命令初始化异常: %s' % traceback.format_exc())
            UI.messageBox('命令初始化失败：\n' + traceback.format_exc())
        finally:
            _flush_build_log()


class CommandInputChangedHandler(adsk.core.InputChangedEventHandler):
    """联动：① 颈部外径 / 单边间隙 变化时刷新盖子内腔直径（派生只读）；
    ② 任意参数变化时重绘左侧剖面预览图。"""

    def __init__(self):
        super().__init__()

    def notify(self, args):
        try:
            inputs = args.inputs
            changed = args.input
            if changed.id in ('neck_diameter', 'lid_clearance'):
                neck = inputs.itemById('neck_diameter')
                clearance = inputs.itemById('lid_clearance')
                cav = inputs.itemById('lid_cavity_diameter')
                if neck and clearance and cav:
                    cav.text = '{:.2f} mm'.format(
                        (neck.value + 2 * clearance.value) * 10)
            # 预览图：内部按参数指纹去重，重复事件不会重画
            refresh_preview(inputs)
        except Exception:
            _log_append('inputChanged 异常: %s'
                        % traceback.format_exc().strip().splitlines()[-1])


class CommandValidateInputsHandler(adsk.core.ValidateInputsEventHandler):
    """备份联动通道：validateInputs 在输入变化时必定被 Fusion 调用，与 inputChanged 冗余保险。"""

    def __init__(self):
        super().__init__()

    def notify(self, args):
        try:
            inputs = args.inputs
            neck = inputs.itemById('neck_diameter')
            clearance = inputs.itemById('lid_clearance')
            cav = inputs.itemById('lid_cavity_diameter')
            if neck and clearance and cav:
                cav.text = '{:.2f} mm'.format((neck.value + 2 * clearance.value) * 10)
            refresh_preview(inputs)
            return True
        except Exception:
            _log_append('validateInputs 异常: %s'
                        % traceback.format_exc().strip().splitlines()[-1])
            return True


class CommandDestroyHandler(adsk.core.CommandEventHandler):
    def __init__(self):
        super().__init__()

    def notify(self, args):
        # 命令销毁时绝不能调用 adsk.terminate()（那会卸载整个插件、让按钮消失）。
        # handler 统一保存在 HANDLERS 中防 GC，命令销毁后事件绑定自动失效，
        # 插件卸载（stop）时再统一释放，无需在此清理。
        # 预览图只在本次命令期间有效，顺手清掉临时文件。
        _PREVIEW['img'] = None
        _PREVIEW['ctrls'] = {}
        _cleanup_preview(keep=0)


def validate_params(params):
    """校验参数间约束。params 值为 cm（Fusion 内部单位），返回错误列表（空=通过）。"""
    errors = []
    jar_d, jar_h = params['jar_diameter'], params['jar_height']
    wall = params['wall_thickness']
    base = params['base_thickness']
    neck_d, neck_h = params['neck_diameter'], params['neck_height']
    trans_h = params['transition_height']
    neck_wall = params['neck_wall_thickness']
    lid_d, lid_h = params['lid_diameter'], params['lid_height']
    clearance = params['lid_clearance']
    lid_cav_d, lid_cav_depth = params['lid_cavity_diameter'], params['lid_cavity_depth']

    # 基本正值
    if jar_d <= 0:
        errors.append('罐体外径必须为正数。')
    if jar_h <= 0:
        errors.append('主体高度必须为正数。')
    if lid_d <= 0:
        errors.append('盖子外径必须为正数。')
    if lid_h <= 0:
        errors.append('盖子高度必须为正数。')

    # 罐体壁厚：内腔直径 = 外径 - 2*壁厚，必须 > 0
    if wall <= 0:
        errors.append('罐体壁厚必须为正数。')
    elif jar_d > 0 and 2 * wall >= jar_d:
        errors.append('罐体壁厚过大：内腔直径（{:.1f} mm）必须大于 0，壁厚需小于外径的一半（{:.1f} mm）。'
                      .format((jar_d - 2 * wall) * 10, jar_d / 2 * 10))

    # 内腔底部厚度：必须小于主体高度，否则内腔切穿
    if base <= 0:
        errors.append('内腔底部厚度必须为正数。')
    elif jar_h > 0 and base >= jar_h:
        errors.append('内腔底部厚度（{:.1f} mm）必须小于主体高度（{:.1f} mm）。'
                      .format(base * 10, jar_h * 10))

    # 颈部外径 < 罐体外径
    if neck_d <= 0:
        errors.append('颈部外径必须为正数。')
    elif jar_d > 0 and neck_d >= jar_d:
        errors.append('颈部外径（{:.1f} mm）必须小于罐体外径（{:.1f} mm）。'
                      .format(neck_d * 10, jar_d * 10))

    # 颈部壁厚：颈部内径 = 颈部外径 - 2*颈部壁厚，必须 > 0
    if neck_wall <= 0:
        errors.append('颈部壁厚必须为正数。')
    elif neck_d > 0 and 2 * neck_wall >= neck_d:
        errors.append('颈部壁厚过大：颈部内径（{:.1f} mm）必须大于 0。'
                      .format((neck_d - 2 * neck_wall) * 10))

    # 过渡段高度约束：外壁从罐体半径收窄到颈部半径，过渡段高度必须能容纳半径差
    # 否则放样过渡过陡甚至无法生成
    if trans_h <= 0:
        errors.append('过渡段高度必须为正数。')
    elif jar_d > 0 and neck_d > 0:
        radius_diff = (jar_d - neck_d) / 2  # 罐体半径 - 颈部半径
        if trans_h < radius_diff:
            errors.append('过渡段高度（{:.1f} mm）不能小于罐体与颈部半径之差（{:.1f} mm）。'
                          .format(trans_h * 10, radius_diff * 10))

    # 直颈高度为正
    if neck_h <= 0:
        errors.append('直颈高度必须为正数。')

    # 单边间隙为正（盖子内腔直径 = 颈部外径 + 2×单边间隙，派生值）
    if clearance <= 0:
        errors.append('单边间隙必须为正数。')

    # 盖子内腔（派生值）：直径必须为正且 < 盖子外径；深度 < 盖子高度
    if lid_cav_d <= 0:
        errors.append('盖子内腔直径必须为正数。')
    elif lid_d > 0 and lid_cav_d >= lid_d:
        errors.append('盖子内腔直径（{:.1f} mm）必须小于盖子外径（{:.1f} mm），'
                      '请减小单边间隙或增大盖子外径。'
                      .format(lid_cav_d * 10, lid_d * 10))
    if lid_cav_depth <= 0:
        errors.append('盖子内腔深度必须为正数。')
    elif lid_h > 0 and lid_cav_depth >= lid_h:
        errors.append('盖子内腔深度（{:.1f} mm）必须小于盖子高度（{:.1f} mm）。'
                      .format(lid_cav_depth * 10, lid_h * 10))

    return errors


class CommandExecuteHandler(adsk.core.CommandEventHandler):
    def __init__(self):
        super().__init__()

    def notify(self, args):
        try:
            inputs = args.command.commandInputs
            # 读取当前参数（含派生值：盖子内腔直径 = 颈部外径 + 2×单边间隙）
            params = collect_params(inputs)

            # 参数约束校验（单位换算：Fusion 内部 cm，报错信息转 mm）
            errors = validate_params(params)
            if errors:
                UI.messageBox('参数校验未通过：\n\n- ' + '\n- '.join(errors))
                return

            design = adsk.fusion.Design.cast(APP.activeProduct)
            if not design:
                UI.messageBox('请先打开一个 Fusion 设计文档。')
                return

            # 读取基准平面选择（可选）
            base_plane = None
            plane_sel = inputs.itemById('base_plane')
            if plane_sel and plane_sel.selectionCount > 0:
                base_plane = plane_from_selection(plane_sel.selection(0).entity)

            APP.activeViewport.isAutoFitEnabled = False
            jar_occ, lid_occ = generate_storage_jar(design, params, base_plane)
            APP.activeViewport.isAutoFitEnabled = True

            # 生成成功后保存当前参数，下次打开对话框自动回填
            save_last_params(params)

            UI.messageBox(
                '储物罐生成完成！\n\n'
                '  罐体: {}\n'
                '  盖子: {}\n\n'
                '尺寸参数（mm）：\n'
                '  罐体外径 {:.1f} / 高度 {:.1f}\n'
                '  颈部外径 {:.1f} / 高度 {:.1f}\n'
                '  盖子外径 {:.1f} / 高度 {:.1f}\n'
                '  盖子内腔直径 {:.1f}（单边间隙 {:.2f}）'.format(
                    jar_occ.name, lid_occ.name,
                    params['jar_diameter'] * 10, params['jar_height'] * 10,
                    params['neck_diameter'] * 10, params['neck_height'] * 10,
                    params['lid_diameter'] * 10, params['lid_height'] * 10,
                    params['lid_cavity_diameter'] * 10,
                    params['lid_clearance'] * 10))
        except Exception:
            UI.messageBox('生成失败：\n' + traceback.format_exc())


# ---------------------------------------------------------------- 加载/卸载 --

def run(context):
    global APP, UI, _COMMAND_HANDLER_REGISTERED, preview
    try:
        APP = adsk.core.Application.get()
        UI = APP.userInterface

        # 每次 Run 都从磁盘重新加载渲染器：Fusion 的解释器常驻，靠
        # sys.modules 缓存的话，改了 preview.py 再 Stop→Run 也不生效。
        ok_src, src_info = preview_source_info()
        preview = load_preview_module()
        note = '插件重载：preview.py %s -> %s' % (
            src_info if ok_src else '信息不可用',
            '模块已重新加载' if preview is not None else '加载失败，将用随包静态图')
        if preview is not None:
            # 立刻渲染一帧，把渲染器可用性钉死在日志里
            try:
                _p = dict(DEFAULTS)
                _p['lid_cavity_diameter'] = (
                    DEFAULTS['neck_diameter'] + 2 * DEFAULTS['lid_clearance'])
                _ok = preview.render(_p, _next_preview_path())
                note += '｜渲染器自检：%s' % (
                    'OK' if _ok else '失败 %s'
                    % (getattr(preview, 'LAST_ERROR', '') or '未知'))
            except Exception:
                note += '｜渲染器自检异常：%s' % traceback.format_exc()
        _RELOAD_NOTE['text'] = note
        _log_append(note)

        _PREVIEW['last_key'] = None      # 新会话重新渲染首帧
        _PREVIEW['img'] = None
        _PREVIEW['ctrls'] = {}
        _new_preview_tag()               # 换一批全新文件名，绕开 Fusion 图片缓存
        _cleanup_preview(keep=0)

        command_defs = UI.commandDefinitions
        cmd_def = command_defs.itemById(COMMAND_ID)
        if not cmd_def:
            cmd_def = command_defs.addButtonDefinition(
                COMMAND_ID, COMMAND_NAME, COMMAND_DESCRIPTION)
            cmd_def.tooltip = COMMAND_NAME
            cmd_def.tooltipDescription = COMMAND_DESCRIPTION

        # 必须保存 handler 引用，否则被 GC 后点击命令无反应
        if not _COMMAND_HANDLER_REGISTERED:
            on_created = CommandCreatedHandler()
            HANDLERS.append(on_created)
            cmd_def.commandCreated.add(on_created)
            _COMMAND_HANDLER_REGISTERED = True

        # 放到"设计"工作空间工具栏：SOLID 标签页 > 创建面板
        solid_ws = UI.workspaces.itemById('FusionSolidEnvironment')
        toolbar = solid_ws.toolbarPanels.itemById('SolidCreatePanel')
        if toolbar:
            controls = toolbar.controls
            cmd_control = controls.itemById(COMMAND_ID)
            if not cmd_control:
                controls.addCommand(cmd_def)
    except Exception:
        if UI:
            UI.messageBox('加载储物罐生成器失败：\n' + traceback.format_exc())


def stop(context):
    global APP, UI
    try:
        APP = adsk.core.Application.get()
        UI = APP.userInterface

        _cleanup_preview(keep=0)
        _PREVIEW['last_key'] = None

        cmd_def = UI.commandDefinitions.itemById(COMMAND_ID)
        if cmd_def:
            cmd_def.deleteMe()

        solid_ws = UI.workspaces.itemById('FusionSolidEnvironment')
        toolbar = solid_ws.toolbarPanels.itemById('SolidCreatePanel')
        if toolbar:
            controls = toolbar.controls
            cmd_control = controls.itemById(COMMAND_ID)
            if cmd_control:
                cmd_control.deleteMe()
    except Exception:
        pass
