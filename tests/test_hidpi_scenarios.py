"""针对用户报告的六类 HiDPI/多屏故障的行为测试。

与 tests/test_hidpi.py 的宽松契约测试不同，这里按真实场景断言数值正确性：
渲染按像素比、尺寸按逻辑单位、截图按物理像素、布局按缩放重算、
坐标按所在屏幕、切换按事件监听。
"""

import pytest

from desktop.hidpi import (
    HiDPIContext,
    Monitor,
    audit_hidpi,
    build_hidpi,
    determinism_hidpi,
    dpi_capture_physical,
    dpi_layout_recalc,
    dpi_logical_unit,
    dpi_pixel_ratio,
    dpi_screen_coord,
    dpi_switch_event,
    fallback_hidpi,
    load_hidpi,
    metrics_hidpi,
    render_hidpi,
    replay_hidpi,
    validate_hidpi,
)


# 典型双屏环境：笔记本 1x（1920x1080）+ 4K 显示器 2x（逻辑 1920x1080）。
@pytest.fixture()
def dual_screen():
    return build_hidpi([
        {
            "id": "laptop",
            "logical_width": 1920,
            "logical_height": 1080,
            "physical_width": 1920,
            "physical_height": 1080,
            "logical_x": 0,
            "primary": True,
        },
        {
            "id": "4k",
            "logical_width": 1920,
            "logical_height": 1080,
            "physical_width": 3840,
            "physical_height": 2160,
            "logical_x": 1920,
        },
    ])


# ---------------------------------------------------------------------------
# 1. 渲染按屏幕像素比
# ---------------------------------------------------------------------------


class TestPixelRatio:
    def test_ratio_from_physical_over_logical(self, dual_screen):
        mon_4k = dual_screen.get_monitor("4k")
        assert mon_4k.scale == 2.0
        assert dpi_pixel_ratio(mon_4k) == 2.0
        assert dpi_pixel_ratio(dual_screen.get_monitor("laptop")) == 1.0

    def test_ratio_from_dpi(self):
        # 150% 缩放对应 144 DPI（基准 96）。
        assert dpi_pixel_ratio({"dpi": 144}) == pytest.approx(1.5)

    def test_ratio_safe_default(self):
        assert dpi_pixel_ratio(None) == 1.0
        assert dpi_pixel_ratio("garbage") == 1.0
        assert dpi_pixel_ratio(0) == 1.0

    def test_render_uses_target_screen_ratio(self, dual_screen):
        element = {"bounds": {"x": 0, "y": 0, "width": 100, "height": 50}, "font_size": 16}
        on_laptop = render_hidpi(element, dual_screen, monitor_id="laptop")
        on_4k = render_hidpi(element, dual_screen, monitor_id="4k")
        assert on_laptop["physical_bounds"]["width"] == 100
        assert on_4k["physical_bounds"]["width"] == 200
        assert on_4k["physical_bounds"]["height"] == 100
        assert on_4k["physical_font_size"] == 32


# ---------------------------------------------------------------------------
# 2. 尺寸按逻辑单位换算
# ---------------------------------------------------------------------------


class TestLogicalUnit:
    def test_physical_to_logical_on_150_percent(self):
        # 物理 150px 在 1.5x 屏幕上对应逻辑 100。
        assert dpi_logical_unit(150, 1.5) == 100.0

    def test_logical_to_physical_roundtrip(self):
        for ratio in (1.0, 1.25, 1.5, 2.0):
            logical = 320
            physical = dpi_logical_unit(logical, ratio, to_physical=True)
            assert dpi_logical_unit(physical, ratio) == logical

    def test_rect_conversion(self):
        rect = {"x": 0, "y": 0, "width": 200, "height": 100}
        physical = dpi_logical_unit(rect, 2.0, to_physical=True)
        assert physical == {"x": 0.0, "y": 0.0, "width": 400.0, "height": 200.0}
        assert dpi_logical_unit(physical, 2.0) == rect

    def test_window_dragged_from_4k_to_laptop_keeps_logical_size(self, dual_screen):
        # 窗口在 4K 屏上物理宽 800px；应用只应记住逻辑宽 400。
        logical_width = dpi_logical_unit(800, dual_screen.get_monitor("4k"))
        assert logical_width == 400.0
        # 拖回 1x 笔记本屏：物理尺寸变为 400，逻辑尺寸不变，不会“缩一半”。
        laptop_physical = dpi_logical_unit(
            logical_width, dual_screen.get_monitor("laptop"), to_physical=True
        )
        assert laptop_physical == 400.0


# ---------------------------------------------------------------------------
# 3. 截图按物理像素（含边界取整，不能少一圈）
# ---------------------------------------------------------------------------


class TestCapturePhysical:
    def test_integer_ratio_exact_coverage(self):
        result = dpi_capture_physical(
            {"x": 10, "y": 20, "width": 100, "height": 50}, 2.0
        )
        assert result == {"x": 20, "y": 40, "width": 200, "height": 100}

    def test_fractional_ratio_covers_full_selection(self):
        # 150% 缩放：宽 33 逻辑 -> 物理 49.5，必须向上覆盖到 50 而不是截 49。
        result = dpi_capture_physical(
            {"x": 0, "y": 0, "width": 33, "height": 33}, 1.5
        )
        assert result["width"] == 50
        assert result["height"] == 50
        # 原点向下取整，保证选框左上边缘也不丢。
        offset = dpi_capture_physical(
            {"x": 1, "y": 1, "width": 10, "height": 10}, 1.5
        )
        assert offset["x"] == 1  # floor(1.5)
        assert offset["width"] == 16  # ceil(11*1.5) - floor(1.5) = 17 - 1

    def test_capture_never_smaller_than_logical_on_hidpi(self):
        result = dpi_capture_physical(
            {"x": 5, "y": 5, "width": 1, "height": 1}, 2.0
        )
        assert result["width"] >= 2 and result["height"] >= 2


# ---------------------------------------------------------------------------
# 4. 布局按缩放重算
# ---------------------------------------------------------------------------


class TestLayoutRecalc:
    def test_150_percent_scales_spacing_and_font(self):
        base = {
            "direction": "horizontal",
            "gap": 8,
            "children": [
                {"id": "ok", "width": 80, "height": 32, "font_size": 14, "padding": 4},
                {"id": "cancel", "width": 80, "height": 32, "font_size": 14, "padding": 4},
            ],
        }
        out = dpi_layout_recalc(base, 1.5)
        assert out["gap"] == 12
        assert out["children"][0]["width"] == 120
        assert out["children"][0]["font_size"] == 21
        assert out["children"][0]["padding"] == 6
        # 结构保持不变，按钮不会重叠。
        assert [c["id"] for c in out["children"]] == ["ok", "cancel"]

    def test_recalc_uses_monitor_ratio_from_context(self, dual_screen):
        base = {"width": 100, "height": 100}
        out = dpi_layout_recalc(base, context=dual_screen, monitor_id="4k")
        assert out["width"] == 200
        assert out["_recalc"]["to_scale"] == 2.0


# ---------------------------------------------------------------------------
# 5. 坐标按所在屏幕
# ---------------------------------------------------------------------------


class TestScreenCoord:
    def test_locates_monitor_and_converts_coordinates(self, dual_screen):
        # 全局逻辑点 (2500, 300) 落在 4K 屏（其逻辑原点为 (1920, 0)）。
        result = dpi_screen_coord((2500, 300), dual_screen)
        assert result["monitor_id"] == "4k"
        assert result["local_logical"] == {"x": 580.0, "y": 300.0}
        # 物理坐标按 4K 屏自己的 2.0 像素比，而不是笔记本的 1.0。
        assert result["local_physical"] == {"x": 1160.0, "y": 600.0}

    def test_point_on_laptop_uses_laptop_ratio(self, dual_screen):
        result = dpi_screen_coord((500, 400), dual_screen)
        assert result["monitor_id"] == "laptop"
        assert result["local_physical"] == {"x": 500.0, "y": 400.0}

    def test_point_outside_all_screens_falls_back_nearest(self, dual_screen):
        result = dpi_screen_coord((99999, 99999), dual_screen)
        assert result["monitor_id"] == "4k"  # 最靠右上的屏幕，不抛异常


# ---------------------------------------------------------------------------
# 6. 切换按事件监听
# ---------------------------------------------------------------------------


class TestSwitchEvent:
    def test_listener_fires_on_cross_screen_move(self, dual_screen):
        received = []
        dpi_switch_event(
            lambda ev: received.append(ev),
            dual_screen,
        )
        event = dpi_switch_event(
            {"type": "screen-change", "from_monitor": "laptop", "to_monitor": "4k"},
            dual_screen,
        )
        assert len(received) == 2  # 订阅回调一次 + 分发回调一次
        assert event["pixel_ratio"] == 2.0
        assert dual_screen.current_monitor_id == "laptop"  # 事件本身不改焦点

    def test_unsubscribe_stops_delivery(self, dual_screen):
        calls = []
        event = dpi_switch_event(lambda ev: calls.append(ev), dual_screen)
        unsubscribe = event["unsubscribe"]
        unsubscribe()
        dpi_switch_event({"to_monitor": "4k"}, dual_screen)
        # 退订后只剩订阅当时的那一次回调。
        assert len(calls) == 1

    def test_replay_moves_focus_across_screens(self, dual_screen):
        result = replay_hidpi(
            [
                {"to_monitor": "4k"},
                {"to_monitor": "laptop"},
                {"to_monitor": "4k"},
            ],
            dual_screen,
        )
        assert result["all_delivered"] is True
        assert result["final_monitor_id"] == "4k"
        assert [step["pixel_ratio"] for step in result["trace"]] == [2.0, 1.0, 2.0]


# ---------------------------------------------------------------------------
# 管线函数
# ---------------------------------------------------------------------------


class TestPipeline:
    def test_load_and_build(self, dual_screen):
        ctx = load_hidpi([
            {"id": "a", "logical_width": 800, "logical_height": 600,
             "physical_width": 800, "physical_height": 600},
        ])
        assert isinstance(ctx, HiDPIContext)
        assert ctx.get_monitor().id == "a"
        assert metrics_hidpi(ctx)["monitor_count"] == 1

    def test_mixed_dpi_detection(self, dual_screen):
        metrics = metrics_hidpi(dual_screen)
        assert metrics["mixed_dpi"] is True
        assert metrics["pixel_ratios"] == [1.0, 2.0]

    def test_validate_accepts_well_formed_environment(self, dual_screen):
        report = validate_hidpi(dual_screen)
        assert report["valid"] is True
        assert report["issues"] == []

    def test_validate_flags_ratio_mismatch(self):
        ctx = build_hidpi([{
            "id": "bad",
            "logical_width": 1920,
            "logical_height": 1080,
            "physical_width": 1920,  # 与 1x 逻辑宽相同，但下面声明 2x
            "physical_height": 1080,
            "scale": 2.0,
        }])
        report = validate_hidpi(ctx)
        assert report["valid"] is False
        assert any(i["code"] == "ratio-mismatch" for i in report["issues"])

    def test_audit_flags_missing_listener_and_mixed_dpi(self, dual_screen):
        findings = audit_hidpi(dual_screen)
        codes = {f["code"] for f in findings}
        assert "no-screen-change-listener" in codes
        assert "fixed-layout-under-mixed-dpi" in codes
        assert "render-without-pixel-ratio" in codes

    def test_fallback_is_safe_single_1x_screen(self):
        ctx = fallback_hidpi("driver-crash")
        assert metrics_hidpi(ctx)["pixel_ratios"] == [1.0]
        assert validate_hidpi(ctx)["valid"] is True

    def test_determinism_across_repeated_renders(self, dual_screen):
        element = {"bounds": {"x": 0, "y": 0, "width": 123, "height": 77}}
        report = determinism_hidpi(element, dual_screen, runs=5)
        assert report["deterministic"] is True
        assert len(set(report["hashes"])) == 1

    def test_monitor_auto_layout_origin(self):
        ctx = build_hidpi([
            {"id": "a", "logical_width": 1366, "logical_height": 768,
             "physical_width": 1366, "physical_height": 768},
            {"id": "b", "logical_width": 1920, "logical_height": 1080,
             "physical_width": 3840, "physical_height": 2160},
        ])
        b = ctx.get_monitor("b")
        assert b.logical_x == 1366  # 自动横向铺排
        assert b.scale == 2.0
