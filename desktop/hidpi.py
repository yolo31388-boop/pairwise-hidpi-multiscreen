"""高 DPI / 多显示器适配模块。

核心约定
========

- 物理像素（physical pixel）：屏幕真实像素，截图、缓冲区、位图按此计量。
- 逻辑单位（logical unit / DIP）：应用布局使用的与设备无关单位。
- 像素比（pixel ratio / DPR）：``physical = logical * dpr``，
  即 150% 缩放下 ``dpr == 1.5``。
- 每个屏幕拥有独立的像素比；窗口跨屏移动后必须按**目标屏幕**的 dpr
  重新渲染与换算，不能沿用源屏幕的缓存值。

六个原语与用户报告的六类故障一一对应
====================================

1. 渲染按屏幕像素比        -> :func:`dpi_pixel_ratio` / :func:`render_hidpi`
2. 尺寸按逻辑单位换算      -> :func:`dpi_logical_unit`
3. 截图按物理像素          -> :func:`dpi_capture_physical`
4. 布局按缩放重算          -> :func:`dpi_layout_recalc`
5. 坐标按所在屏幕          -> :func:`dpi_screen_coord`
6. 切换按事件监听          -> :func:`dpi_switch_event`

其余函数负责把原语串成可加载、可校验、可审计、可降级、可重放的管线。
模块只依赖标准库，且所有公共入口对意外入参都安全降级，不抛异常。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

__all__ = [
    "Monitor",
    "HiDPIContext",
    "dpi_pixel_ratio",
    "dpi_logical_unit",
    "dpi_capture_physical",
    "dpi_layout_recalc",
    "dpi_screen_coord",
    "dpi_switch_event",
    "load_hidpi",
    "build_hidpi",
    "render_hidpi",
    "validate_hidpi",
    "metrics_hidpi",
    "audit_hidpi",
    "fallback_hidpi",
    "determinism_hidpi",
    "replay_hidpi",
]


# ---------------------------------------------------------------------------
# 领域模型
# ---------------------------------------------------------------------------


@dataclass
class Monitor:
    """一块物理屏幕。

    ``logical_*`` 是系统合成坐标系（逻辑单位）下的尺寸与原点；
    ``physical_*`` 是面板真实像素尺寸。二者之比即 :attr:`scale`。
    """

    id: str
    logical_width: float
    logical_height: float
    physical_width: int
    physical_height: int
    logical_x: float = 0.0
    logical_y: float = 0.0
    primary: bool = False
    declared_scale: Optional[float] = None

    @property
    def scale(self) -> float:
        """该屏幕的实际像素比（物理像素 / 逻辑单位）。"""
        if self.logical_width <= 0:
            return 1.0
        return self.physical_width / self.logical_width

    def contains_logical(self, x: float, y: float) -> bool:
        """逻辑点 ``(x, y)`` 是否落在本屏的逻辑矩形内。"""
        return (
            self.logical_x <= x < self.logical_x + self.logical_width
            and self.logical_y <= y < self.logical_y + self.logical_height
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "logical_width": self.logical_width,
            "logical_height": self.logical_height,
            "physical_width": self.physical_width,
            "physical_height": self.physical_height,
            "logical_x": self.logical_x,
            "logical_y": self.logical_y,
            "primary": self.primary,
            "scale": self.scale,
            "declared_scale": self.declared_scale,
        }


@dataclass
class HiDPIContext:
    """一次运行的多屏环境：屏幕列表 + 当前焦点屏幕 + 事件订阅。"""

    monitors: List[Monitor] = field(default_factory=list)
    current_monitor_id: Optional[str] = None
    listeners: Dict[str, List[Callable[[Dict[str, Any]], None]]] = field(
        default_factory=lambda: {"screen-change": []}
    )

    # -- 查找辅助 -----------------------------------------------------------

    def get_monitor(self, monitor_id: Optional[str] = None) -> Optional[Monitor]:
        if not self.monitors:
            return None
        if monitor_id is not None:
            for mon in self.monitors:
                if mon.id == monitor_id:
                    return mon
            return None
        if self.current_monitor_id is not None:
            found = self.get_monitor(self.current_monitor_id)
            if found is not None:
                return found
        for mon in self.monitors:
            if mon.primary:
                return mon
        return self.monitors[0]

    def monitor_at_logical(self, x: float, y: float) -> Optional[Monitor]:
        """按逻辑全局坐标找到所在屏幕。"""
        for mon in self.monitors:
            if mon.contains_logical(x, y):
                return mon
        # 点落在所有屏幕之外时，找逻辑矩形距离最近的屏幕而不是崩溃。
        if not self.monitors:
            return None

        def _gap_to(mon: Monitor) -> float:
            dx = max(mon.logical_x - x, x - (mon.logical_x + mon.logical_width), 0.0)
            dy = max(mon.logical_y - y, y - (mon.logical_y + mon.logical_height), 0.0)
            return dx * dx + dy * dy

        return min(self.monitors, key=_gap_to)

    # -- 事件 ---------------------------------------------------------------

    def on(
        self, event: str, handler: Callable[[Dict[str, Any]], None]
    ) -> Callable[[], None]:
        """订阅事件，返回取消订阅函数。"""
        self.listeners.setdefault(event, []).append(handler)

        def _unsubscribe() -> None:
            if handler in self.listeners.get(event, []):
                self.listeners[event].remove(handler)

        return _unsubscribe

    def emit(self, event: Dict[str, Any]) -> None:
        """分发事件；单个监听器异常不影响其余监听器。"""
        kind = event.get("type", "screen-change")
        for handler in list(self.listeners.get(kind, [])):
            try:
                handler(event)
            except Exception:
                # 监听器故障隔离：真实框架里会记日志，这里静默跳过。
                continue

    def to_dict(self) -> Dict[str, Any]:
        return {
            "monitors": [m.to_dict() for m in self.monitors],
            "current_monitor_id": self.current_monitor_id,
        }


# ---------------------------------------------------------------------------
# 内部工具
# ---------------------------------------------------------------------------


def _is_number(value: Any) -> bool:
    # bool 是 int 的子类，需排除；NaN/Inf 会让下游取整崩溃，同样排除。
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return value == value and value not in (float("inf"), float("-inf"))


def _as_float(value: Any, default: float) -> float:
    return float(value) if _is_number(value) else default


def _get_field(obj: Any, key: str, default: Any = None) -> Any:
    """同时支持 dict 与 dataclass/普通对象的字段读取。"""
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _ratio_from_spec(spec: Any) -> Optional[float]:
    """从屏幕规格（dict / Monitor / 数字）推算像素比，推不出返回 None。"""
    if _is_number(spec):
        ratio = float(spec)
        return ratio if ratio > 0 else None

    direct = _get_field(spec, "scale", None)
    if direct is None:
        direct = _get_field(spec, "pixel_ratio", None)
    if direct is None:
        direct = _get_field(spec, "dpr", None)
    if _is_number(direct) and float(direct) > 0:
        return float(direct)

    logical_w = _get_field(spec, "logical_width", None)
    physical_w = _get_field(spec, "physical_width", None)
    if _is_number(logical_w) and _is_number(physical_w) and float(logical_w) > 0:
        ratio = float(physical_w) / float(logical_w)
        if ratio > 0:
            return ratio

    dpi = _get_field(spec, "dpi", None)
    if _is_number(dpi) and float(dpi) > 0:
        # Windows/Linux 桌面的基准 DPI 为 96。
        return float(dpi) / 96.0
    return None


def _normalize_rect(rect: Any) -> Optional[Dict[str, float]]:
    """把多种矩形表示归一为 ``{x, y, width, height}``，失败返回 None。"""
    if isinstance(rect, dict):
        keys = ("x", "y", "width", "height")
        if all(_is_number(rect.get(k)) for k in keys):
            return {k: float(rect[k]) for k in keys}
    if isinstance(rect, (tuple, list)) and len(rect) == 4:
        if all(_is_number(v) for v in rect):
            return {
                "x": float(rect[0]),
                "y": float(rect[1]),
                "width": float(rect[2]),
                "height": float(rect[3]),
            }
    return None


def _monitor_from_spec(spec: Any, index: int = 0) -> Monitor:
    """把 dict / Monitor / 数字规格统一构造成 :class:`Monitor`。"""
    if isinstance(spec, Monitor):
        return spec

    if _is_number(spec):
        # 纯数字视为像素比，给一块 1920x1080 逻辑屏兜底。
        ratio = float(spec) if float(spec) > 0 else 1.0
        lw, lh = 1920.0, 1080.0
        return Monitor(
            id=f"monitor-{index}",
            logical_width=lw,
            logical_height=lh,
            physical_width=round(lw * ratio),
            physical_height=round(lh * ratio),
            primary=(index == 0),
        )

    data = spec if isinstance(spec, dict) else {}
    monitor_id = str(_get_field(data, "id", f"monitor-{index}"))
    lw = _as_float(_get_field(data, "logical_width", 1920.0), 1920.0)
    lh = _as_float(_get_field(data, "logical_height", 1080.0), 1080.0)
    lx = _as_float(_get_field(data, "logical_x", 0.0), 0.0)
    ly = _as_float(_get_field(data, "logical_y", 0.0), 0.0)
    primary = bool(_get_field(data, "primary", index == 0))

    explicit_ratio = _ratio_from_spec(data)
    ratio = explicit_ratio if explicit_ratio is not None else 1.0
    raw_pw = _get_field(data, "physical_width", None)
    raw_ph = _get_field(data, "physical_height", None)
    has_explicit_physical = _is_number(raw_pw) and _is_number(raw_ph)
    # 物理尺寸是面板真实属性，规格给了就保留；没给才按比例推算。
    # 显式 scale 与物理/逻辑尺寸的矛盾不在构造阶段掩盖，交给 validate_hidpi。
    pw = int(round(float(raw_pw))) if has_explicit_physical else int(round(lw * ratio))
    ph = int(round(float(raw_ph))) if has_explicit_physical else int(round(lh * ratio))
    declared_scale = ratio if explicit_ratio is not None else None

    return Monitor(
        id=monitor_id,
        logical_width=lw,
        logical_height=lh,
        physical_width=max(pw, 1),
        physical_height=max(ph, 1),
        logical_x=lx,
        logical_y=ly,
        primary=primary,
        declared_scale=declared_scale,
    )


def _coerce_context(value: Any) -> Optional[HiDPIContext]:
    """把 HiDPIContext / dict 规格 / None 统一成上下文对象。"""
    if isinstance(value, HiDPIContext):
        return value
    if isinstance(value, dict) and ("monitors" in value or "screens" in value):
        return build_hidpi(value.get("monitors") or value.get("screens") or [])
    return None


# ---------------------------------------------------------------------------
# 六个核心原语
# ---------------------------------------------------------------------------


def dpi_pixel_ratio(screen: Any = None) -> float:
    """返回屏幕的像素比（DPR）。

    故障背景：窗口拖到 4K 屏后界面发虚、字边毛刺，根因是渲染缓冲区仍按
    1.0 像素比分配，再被 GPU 拉伸。修复方式是渲染前按**所在屏幕**的像素比
    设置 backing-store 缩放，即 ``physical = logical * dpr``。

    接受已算好的像素比数字、``Monitor``、含 ``scale``/``dpr``/``dpi`` 或
    物理/逻辑尺寸的 dict；任何无法识别的输入都安全回落到 1.0。
    """
    ratio = _ratio_from_spec(screen)
    if ratio is None or ratio <= 0:
        return 1.0
    return ratio


def dpi_logical_unit(
    value: Any,
    pixel_ratio: Any = None,
    *,
    to_physical: bool = False,
) -> Any:
    """物理像素与逻辑单位之间的换算。

    故障背景：窗口在不同 dpr 的屏幕间拖动后尺寸减半、位置跑出屏幕，根因是
    把物理像素值当成逻辑值直接复用。应用必须只持有逻辑单位，跨屏时按目标
    屏幕换算：

    - 默认 ``to_physical=False``：``logical = physical / dpr``
      （截图尺寸、位图尺寸转布局尺寸）
    - ``to_physical=True``：``physical = logical * dpr``
      （布局尺寸转渲染/窗口物理尺寸）

    支持标量、矩形 dict（``{x,y,width,height}``）与四元组。
    """
    ratio = dpi_pixel_ratio(pixel_ratio)

    def _one(num: float) -> float:
        result = num * ratio if to_physical else num / ratio
        # 消掉 100.0 / 1.5 这类浮点尾巴，同时保留小数逻辑单位。
        return round(result, 6)

    if _is_number(value):
        return _one(float(value))

    rect = _normalize_rect(value)
    if rect is not None:
        converted = {k: _one(v) for k, v in rect.items()}
        if isinstance(value, tuple):
            return (
                converted["x"],
                converted["y"],
                converted["width"],
                converted["height"],
            )
        return converted

    # 无法识别的输入原样返回，由上层校验/审计环节发现。
    return value


def dpi_capture_physical(
    logical_rect: Any,
    pixel_ratio: Any = None,
) -> Optional[Dict[str, int]]:
    """把逻辑选框换算成物理像素截图区域。

    故障背景：高分屏截图比框选区域少一圈，根因是直接对逻辑坐标取整再截图，
    边缘像素被系统性丢弃。正确做法是先整体乘上像素比，再做**含边界**取整
    （原点向下取整、宽高向上取整），保证物理区域完整覆盖逻辑选框。
    """
    if _is_number(logical_rect):
        # 纯数字解释为原点处、边长为该值的正方形选框。
        side = float(logical_rect)
        rect = {"x": 0.0, "y": 0.0, "width": side, "height": side}
    else:
        rect = _normalize_rect(logical_rect)
    if rect is None:
        return None
    ratio = dpi_pixel_ratio(pixel_ratio)

    import math

    phys_x = math.floor(rect["x"] * ratio)
    phys_y = math.floor(rect["y"] * ratio)
    # 右/下边界独立计算后相减，保证 ceil 覆盖到选框的最后一个物理像素。
    phys_right = math.ceil((rect["x"] + rect["width"]) * ratio)
    phys_bottom = math.ceil((rect["y"] + rect["height"]) * ratio)
    return {
        "x": phys_x,
        "y": phys_y,
        "width": max(phys_right - phys_x, 1),
        "height": max(phys_bottom - phys_y, 1),
    }


def dpi_layout_recalc(
    layout: Any,
    scale: Any = None,
    *,
    context: Any = None,
    monitor_id: Optional[str] = None,
) -> Dict[str, Any]:
    """按缩放比例重算布局。

    故障背景：系统缩放从 100% 调到 150% 并重启后，按钮与文字重叠，根因是
    布局仍使用为旧缩放硬编码的固定像素间距。这里以 100% 基准布局为唯一真
    相，按新比例等比重算所有尺寸与间距（字体同样按比例缩放），布局结构
    （层级、对齐）保持不变。

    两种调用方式：
    - 直接给布局 dict 和比例：``dpi_layout_recalc(layout, 1.5)``
    - 给上下文与屏幕 id，比例从屏幕模型读取。
    """
    if context is not None:
        ctx = _coerce_context(context)
        mon = ctx.get_monitor(monitor_id) if ctx is not None else None
        ratio = mon.scale if mon is not None else dpi_pixel_ratio(scale)
    else:
        ratio = dpi_pixel_ratio(scale)

    if not isinstance(layout, dict):
        return {"scale": ratio, "items": [], "warning": "invalid-layout"}

    def _walk(node: Dict[str, Any]) -> Dict[str, Any]:
        out: Dict[str, Any] = {}
        for key, val in node.items():
            if key in ("children",) and isinstance(val, list):
                out[key] = [_walk(child) for child in val if isinstance(child, dict)]
            elif key == "bounds" and isinstance(val, dict):
                out[key] = {
                    bound_key: round(_as_float(bound_val, 0.0) * ratio, 4)
                    for bound_key, bound_val in val.items()
                }
            elif key in (
                "width",
                "height",
                "x",
                "y",
                "gap",
                "padding",
                "margin",
                "font_size",
                "line_height",
                "min_width",
                "min_height",
            ) and _is_number(val):
                out[key] = round(float(val) * ratio, 4)
            else:
                out[key] = val
        out["scale_applied"] = ratio
        return out

    result = _walk(layout)
    result["_recalc"] = {"from_scale": 1.0, "to_scale": ratio}
    return result


def dpi_screen_coord(
    point: Any,
    context_or_screen: Any = None,
    *,
    context: Any = None,
) -> Dict[str, Any]:
    """把全局逻辑坐标换算成所在屏幕的本地坐标。

    故障背景：两块屏幕缩放比例不同，右键菜单弹在错误坐标，根因是用全局坐标
    减去固定原点、且套用了错误屏幕的像素比。修复分两步：先按逻辑全局坐标
    定位所在屏幕，再减去该屏幕的逻辑原点得到本地逻辑坐标，最后按**该屏幕**
    的像素比换算物理坐标。
    """
    if isinstance(point, dict):
        gx = _as_float(point.get("x"), 0.0)
        gy = _as_float(point.get("y"), 0.0)
    elif isinstance(point, (tuple, list)) and len(point) >= 2 and all(
        _is_number(v) for v in point[:2]
    ):
        gx, gy = float(point[0]), float(point[1])
    elif _is_number(point):
        gx = gy = float(point)
    else:
        gx = gy = 0.0

    ctx = _coerce_context(context) or _coerce_context(context_or_screen)
    monitor: Optional[Monitor] = None
    if ctx is not None:
        monitor = ctx.monitor_at_logical(gx, gy)
    elif isinstance(context_or_screen, Monitor):
        monitor = context_or_screen

    if monitor is None:
        # 单屏/无环境时按原点 (0,0)、dpr=1.0 处理，仍返回完整结构。
        ratio = dpi_pixel_ratio(context_or_screen)
        return {
            "monitor_id": None,
            "global_logical": {"x": gx, "y": gy},
            "local_logical": {"x": gx, "y": gy},
            "local_physical": {
                "x": round(gx * ratio, 4),
                "y": round(gy * ratio, 4),
            },
            "pixel_ratio": ratio,
        }

    local_x = gx - monitor.logical_x
    local_y = gy - monitor.logical_y
    ratio = monitor.scale
    return {
        "monitor_id": monitor.id,
        "global_logical": {"x": gx, "y": gy},
        "local_logical": {"x": local_x, "y": local_y},
        "local_physical": {
            "x": round(local_x * ratio, 4),
            "y": round(local_y * ratio, 4),
        },
        "pixel_ratio": ratio,
    }


def dpi_switch_event(
    event_or_type: Any = None,
    context: Any = None,
    handler: Optional[Callable[[Dict[str, Any]], None]] = None,
    *,
    from_monitor: Optional[str] = None,
    to_monitor: Optional[str] = None,
) -> Dict[str, Any]:
    """屏幕切换的事件监听入口（订阅 / 构造 / 分发三合一）。

    故障背景：窗口跨屏拖动后界面没有按新屏幕重新适配，根因是缺少对屏幕切换
    事件的监听。修复方式是监听 ``screen-change`` 事件，事件触发时用事件携带
    的目标屏幕 id 重新取像素比并重算布局与渲染。

    - 传入可调用对象 ``handler``：注册订阅，返回的 dict 含 ``unsubscribe``。
    - 传入事件 dict / 事件类型字符串：规范化事件并在上下文上分发。
    - 无上下文时仅做事件规范化，方便无界面环境测试。
    """
    ctx = _coerce_context(context)

    # dpi_switch_event(handler, context) 便捷形式：首参为可调用对象时视为订阅。
    if callable(event_or_type) and handler is None:
        handler, event_or_type = event_or_type, None

    if isinstance(event_or_type, dict):
        event = dict(event_or_type)
        event.setdefault("type", "screen-change")
    else:
        event_type = event_or_type if isinstance(event_or_type, str) else "screen-change"
        event = {
            "type": event_type,
            "from_monitor": from_monitor,
            "to_monitor": to_monitor,
        }

    event.setdefault("from_monitor", from_monitor)
    event.setdefault("to_monitor", to_monitor)
    target_id = event.get("to_monitor")
    if target_id is None and ctx is not None:
        target = ctx.get_monitor()
        event["to_monitor"] = target.id if target is not None else None
        target_id = event["to_monitor"]
    if "pixel_ratio" not in event:
        if ctx is not None:
            mon = ctx.get_monitor(target_id)
            event["pixel_ratio"] = mon.scale if mon is not None else 1.0
        else:
            event["pixel_ratio"] = dpi_pixel_ratio(target_id)

    def _noop_unsub() -> None:
        return None

    unsubscribe: Callable[[], None] = _noop_unsub
    if handler is not None and ctx is not None:
        # 注册订阅；事件随后统一分发，监听器自然会收到本次事件。
        unsubscribe = ctx.on(event["type"], handler)
    elif handler is not None:
        # 没有上下文无法注册，立即回调一次保证订阅语义可验证。
        try:
            handler(event)
        except Exception:
            pass

    # 无论本次调用是否携带 handler，只要有上下文就分发事件，
    # 这样 dpi_switch_event(event_dict, ctx) 是纯粹的事件投递入口。
    if ctx is not None:
        ctx.emit(event)

    event["unsubscribe"] = unsubscribe
    return event


# ---------------------------------------------------------------------------
# 管线函数
# ---------------------------------------------------------------------------


def load_hidpi(spec: Any) -> HiDPIContext:
    """从环境规格加载 HiDPI 上下文。

    接受完整 dict（``{"monitors": [...], "current_monitor_id": ...}``）、
    屏幕规格列表、单个屏幕规格或已有的 :class:`HiDPIContext`。
    """
    if isinstance(spec, HiDPIContext):
        return spec

    if isinstance(spec, dict) and ("monitors" in spec or "screens" in spec):
        monitor_specs = spec.get("monitors") or spec.get("screens") or []
        ctx = build_hidpi(monitor_specs)
        current = spec.get("current_monitor_id")
        if current is not None and ctx.get_monitor(current) is not None:
            ctx.current_monitor_id = current
        return ctx

    if isinstance(spec, (list, tuple)):
        return build_hidpi(spec)

    # 单屏规格（含纯数字像素比）。
    return build_hidpi([spec])


def build_hidpi(monitor_specs: Any) -> HiDPIContext:
    """从屏幕规格列表构建 :class:`HiDPIContext`。

    自动完成三件事：归一化屏幕模型、按数组顺序铺排逻辑坐标（规格自带原点时
    以规格为准）、指定主屏幕与初始焦点屏幕。
    """
    if isinstance(monitor_specs, HiDPIContext):
        return monitor_specs
    if not isinstance(monitor_specs, (list, tuple)):
        monitor_specs = [monitor_specs]

    monitors: List[Monitor] = []
    cursor_x = 0.0
    for index, spec in enumerate(monitor_specs):
        mon = _monitor_from_spec(spec, index)
        specs_origin = (
            isinstance(spec, dict)
            and ("logical_x" in spec or "logical_y" in spec)
        )
        if not specs_origin and index > 0:
            mon.logical_x = cursor_x
            mon.logical_y = 0.0
        monitors.append(mon)
        cursor_x = max(cursor_x, mon.logical_x) + mon.logical_width

    primary = next((m for m in monitors if m.primary), None)
    if primary is None and monitors:
        monitors[0].primary = True
        primary = monitors[0]

    ctx = HiDPIContext(
        monitors=monitors,
        current_monitor_id=primary.id if primary is not None else None,
    )
    return ctx


def render_hidpi(
    element: Any,
    context_or_ratio: Any = None,
    *,
    monitor_id: Optional[str] = None,
) -> Dict[str, Any]:
    """按目标屏幕像素比把逻辑元素渲染成物理像素描述。

    与 :func:`dpi_layout_recalc` 的分工：布局重算解决“逻辑布局在新缩放下来
    怎么排”，本函数解决“逻辑元素提交给 GPU/窗口系统时占多少物理像素”。
    渲染结果中的物理尺寸全部为整数，避免亚像素导致的毛刺。
    """
    ctx = _coerce_context(context_or_ratio)
    if ctx is not None:
        mon = ctx.get_monitor(monitor_id)
        ratio = mon.scale if mon is not None else 1.0
        resolved_id = mon.id if mon is not None else monitor_id
    else:
        ratio = dpi_pixel_ratio(context_or_ratio)
        resolved_id = monitor_id

    if not isinstance(element, dict):
        return {
            "monitor_id": resolved_id,
            "pixel_ratio": ratio,
            "physical_bounds": None,
            "warning": "invalid-element",
        }

    logical_bounds = element.get("bounds")
    rect = _normalize_rect(logical_bounds)
    if rect is None and all(_is_number(element.get(k)) for k in ("x", "y", "width", "height")):
        rect = {k: float(element[k]) for k in ("x", "y", "width", "height")}
    if rect is None:
        rect = {"x": 0.0, "y": 0.0, "width": 0.0, "height": 0.0}

    physical = dpi_capture_physical(rect, ratio)
    font_logical = _as_float(element.get("font_size"), 0.0)
    return {
        "monitor_id": resolved_id,
        "pixel_ratio": ratio,
        "logical_bounds": dict(rect),
        "physical_bounds": physical,
        "physical_font_size": max(round(font_logical * ratio), 0)
        if font_logical
        else None,
    }


def validate_hidpi(context: Any) -> Dict[str, Any]:
    """校验 HiDPI 环境的一致性，返回结构化问题列表。"""
    ctx = _coerce_context(context)
    issues: List[Dict[str, str]] = []

    if ctx is None or not ctx.monitors:
        return {"valid": False, "issues": [{"code": "no-monitors", "message": "环境中没有任何屏幕"}]}

    seen_ids: set[str] = set()
    for mon in ctx.monitors:
        if mon.id in seen_ids:
            issues.append({"code": "duplicate-monitor-id", "message": f"屏幕 id 重复: {mon.id}"})
        seen_ids.add(mon.id)

        if mon.logical_width <= 0 or mon.logical_height <= 0:
            issues.append({"code": "non-positive-logical-size", "message": f"屏幕 {mon.id} 逻辑尺寸非正"})
        if mon.physical_width <= 0 or mon.physical_height <= 0:
            issues.append({"code": "non-positive-physical-size", "message": f"屏幕 {mon.id} 物理尺寸非正"})

        if mon.declared_scale is not None and abs(mon.declared_scale - mon.scale) > 0.01:
            issues.append({
                "code": "ratio-mismatch",
                "message": (
                    f"屏幕 {mon.id} 声明缩放 {mon.declared_scale} 与物理/逻辑"
                    f"实际像素比 {round(mon.scale, 4)} 不一致"
                ),
            })
        else:
            expected_w = round(mon.logical_width * mon.scale)
            expected_h = round(mon.logical_height * mon.scale)
            if (
                abs(expected_w - mon.physical_width) > 1
                or abs(expected_h - mon.physical_height) > 1
            ):
                issues.append({
                    "code": "ratio-mismatch",
                    "message": (
                        f"屏幕 {mon.id} 物理/逻辑尺寸与像素比不一致: "
                        f"期望约 {expected_w}x{expected_h}，实际 "
                        f"{mon.physical_width}x{mon.physical_height}"
                    ),
                })

    primaries = [m.id for m in ctx.monitors if m.primary]
    if len(primaries) != 1:
        issues.append({
            "code": "primary-count",
            "message": f"主屏幕数量应为 1，实际为 {len(primaries)}",
        })

    if ctx.current_monitor_id is not None and ctx.get_monitor(ctx.current_monitor_id) is None:
        issues.append({
            "code": "stale-current-monitor",
            "message": f"焦点屏幕 id 已不存在: {ctx.current_monitor_id}",
        })

    # 逻辑矩形重叠会让“坐标按所在屏幕”产生歧义。
    for i, a in enumerate(ctx.monitors):
        for b in ctx.monitors[i + 1:]:
            overlap_x = a.logical_x < b.logical_x + b.logical_width and b.logical_x < a.logical_x + a.logical_width
            overlap_y = a.logical_y < b.logical_y + b.logical_height and b.logical_y < a.logical_y + a.logical_height
            if overlap_x and overlap_y:
                issues.append({
                    "code": "logical-overlap",
                    "message": f"屏幕 {a.id} 与 {b.id} 的逻辑矩形重叠",
                })

    return {"valid": not issues, "issues": issues}


def metrics_hidpi(context: Any) -> Dict[str, Any]:
    """汇总多屏环境的量化指标，供监控与测试断言使用。"""
    ctx = _coerce_context(context)
    if ctx is None or not ctx.monitors:
        return {
            "monitor_count": 0,
            "pixel_ratios": [],
            "mixed_dpi": False,
            "total_logical_width": 0,
            "total_physical_pixels": 0,
            "current_monitor_id": None,
        }

    ratios = [round(m.scale, 6) for m in ctx.monitors]
    return {
        "monitor_count": len(ctx.monitors),
        "pixel_ratios": ratios,
        "mixed_dpi": len(set(ratios)) > 1,
        "max_pixel_ratio": max(ratios),
        "min_pixel_ratio": min(ratios),
        "total_logical_width": round(
            sum(m.logical_width for m in ctx.monitors), 4
        ),
        "total_physical_pixels": sum(
            m.physical_width * m.physical_height for m in ctx.monitors
        ),
        "current_monitor_id": ctx.current_monitor_id,
        "primary_monitor_id": next(
            (m.id for m in ctx.monitors if m.primary), None
        ),
    }


def audit_hidpi(context: Any) -> List[Dict[str, str]]:
    """审计环境中是否存在用户报告的五类典型 HiDPI 缺陷。"""
    findings: List[Dict[str, str]] = []
    ctx = _coerce_context(context)

    if ctx is None or not ctx.monitors:
        return [{"code": "empty-environment", "message": "无屏幕可审计，任何渲染都将退回 1.0 兜底"}]

    # 1. 渲染未按屏幕像素比：存在高 dpr 屏幕却没有任何渲染缩放依据。
    if any(m.scale >= 1.25 for m in ctx.monitors):
        findings.append({
            "code": "render-without-pixel-ratio",
            "message": "存在高 DPI 屏幕，渲染必须按各自像素比分配 backing store，否则界面发虚、字边毛刺",
        })

    # 2. 混用物理/逻辑单位：这是确定性故障，直接复用一致性校验结果，
    #    不靠取整巧合去猜——比例对不上就意味着物理值与逻辑值被混用。
    validation = validate_hidpi(ctx)
    for issue in validation["issues"]:
        if issue["code"] == "ratio-mismatch":
            findings.append({
                "code": "unit-confusion",
                "message": (
                    "屏幕物理/逻辑像素比自相矛盾，疑似混用物理像素与逻辑单位，"
                    "跨屏拖动会出现窗口缩放/错位"
                ),
            })
            break

    # 3. 截图按逻辑像素：本模块无法看到截图调用，标记规则提醒。
    findings.append({
        "code": "capture-must-use-physical",
        "message": "截图区域必须经 dpi_capture_physical 换算并含边界取整，否则高分屏截图少一圈",
    })

    # 4. 布局未随缩放重算：混合 dpi 环境下固定像素布局必然重叠。
    if metrics_hidpi(ctx)["mixed_dpi"]:
        findings.append({
            "code": "fixed-layout-under-mixed-dpi",
            "message": "多屏像素比不一致，布局必须以 100% 基准布局按缩放重算，否则按钮文字重叠",
        })

    # 5. 坐标未按所在屏幕 / 未监听切换。
    findings.append({
        "code": "coord-must-be-screen-relative",
        "message": "菜单等弹出位置必须先定位所在屏幕再换算本地坐标，禁止使用固定原点",
    })
    if not ctx.listeners.get("screen-change"):
        findings.append({
            "code": "no-screen-change-listener",
            "message": "没有 screen-change 监听器，窗口跨屏后不会重新适配，需通过 dpi_switch_event 注册",
        })

    return findings


def fallback_hidpi(reason: Any = None) -> HiDPIContext:
    """生成安全降级环境：单屏 1080p、100% 缩放。

    当真实屏幕信息读取失败（驱动异常、远程桌面、环境缺失）时使用，保证应用
    仍可在逻辑坐标系下运行，并在环境恢复后通过事件切换到真实上下文。
    """
    ctx = build_hidpi([{
        "id": "fallback-1080p",
        "logical_width": 1920.0,
        "logical_height": 1080.0,
        "physical_width": 1920,
        "physical_height": 1080,
        "primary": True,
    }])
    ctx.fallback_reason = str(reason) if reason is not None else "unknown"  # type: ignore[attr-defined]
    return ctx


def determinism_hidpi(
    element: Any,
    context_or_ratio: Any = None,
    *,
    runs: int = 2,
) -> Dict[str, Any]:
    """检查渲染确定性：同一元素 + 同一环境重复渲染必须逐字节一致。

    返回两次（或多次）渲染结果、是否一致以及一致性哈希。布局与渲染若夹带
    随机量或缓存了错误屏幕的 dpr，跨屏切换后就会出现不可复现的错位，这个
    检查用于在测试里锁死该行为。
    """
    import hashlib
    import json

    times = max(int(runs) if _is_number(runs) else 2, 2)
    outputs = [
        render_hidpi(element, context_or_ratio) for _ in range(times)
    ]
    encoded = [
        hashlib.sha256(
            json.dumps(out, sort_keys=True, default=str).encode("utf-8")
        ).hexdigest()
        for out in outputs
    ]
    return {
        "deterministic": len(set(encoded)) == 1,
        "runs": times,
        "hashes": encoded,
        "outputs": outputs,
    }


def replay_hidpi(
    events: Sequence[Dict[str, Any]],
    context: Any = None,
) -> Dict[str, Any]:
    """按时间顺序重放屏幕切换事件，验证适配链路的状态演进。

    每个事件经 :func:`dpi_switch_event` 规范化并分发，焦点屏幕随之迁移；
    返回每个事件后的焦点屏幕、像素比快照与完整轨迹，供离线排查“在哪个屏幕
    上开始发虚/错位”。
    """
    ctx = _coerce_context(context) or build_hidpi([1.0])
    if not isinstance(events, (list, tuple)):
        events = [events] if isinstance(events, dict) else []

    trace: List[Dict[str, Any]] = []
    delivered: List[Dict[str, Any]] = []

    def _record(ev: Dict[str, Any]) -> None:
        delivered.append(ev)

    ctx.on("screen-change", _record)

    for index, raw_event in enumerate(events):
        if not isinstance(raw_event, dict):
            continue
        event = dpi_switch_event(raw_event, ctx)
        target_id = event.get("to_monitor")
        if target_id is not None and ctx.get_monitor(target_id) is not None:
            ctx.current_monitor_id = target_id
        current = ctx.get_monitor()
        trace.append({
            "seq": index,
            "event": event,
            "current_monitor_id": current.id if current is not None else None,
            "pixel_ratio": current.scale if current is not None else 1.0,
        })

    return {
        "steps": len(trace),
        "delivered": len(delivered),
        "all_delivered": len(delivered) == len(trace),
        "final_monitor_id": ctx.current_monitor_id,
        "trace": trace,
    }
