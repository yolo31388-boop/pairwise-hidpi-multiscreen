# pairwise-hidpi-multiscreen

## 领域

应用开发

## 主题

多显示器与高 DPI

## 说明

渲染按像素比、尺寸按逻辑单位、坐标按屏幕。

六类故障与修复原语的对应：

| 故障现象 | 修复要求 | 核心函数 |
| --- | --- | --- |
| 4K 屏界面发虚、字边毛刺 | 渲染按屏幕像素比 | `dpi_pixel_ratio` / `render_hidpi` |
| 跨屏拖动窗口缩一半、跑到屏外 | 尺寸按逻辑单位换算 | `dpi_logical_unit` |
| 高分屏截图比框选少一圈 | 截图按物理像素（含边界取整） | `dpi_capture_physical` |
| 改缩放后按钮文字重叠 | 布局按缩放重算 | `dpi_layout_recalc` |
| 右键菜单弹在错误坐标 | 坐标按所在屏幕 | `dpi_screen_coord` |
| 跨屏切换不适配 | 切换按事件监听 | `dpi_switch_event` |

约定：`physical = logical * dpr`；应用只持有逻辑单位，跨屏时按目标屏幕
的像素比换算；所有公共入口对异常入参安全降级，不抛异常。

## 目录

- `desktop/__init__.py`
- `desktop/hidpi.py`：屏幕模型（`Monitor` / `HiDPIContext`）+ 六个核心原语 + 管线函数
- `tests/test_hidpi.py`：15 个参数化契约用例
- `tests/test_hidpi_scenarios.py`：六类故障场景的行为断言
- `conftest.py`：把仓库根目录加入 `sys.path`

## 运行

```bash
python -m pytest -q
```
