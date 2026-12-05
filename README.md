# pairwise-hidpi-multiscreen

## 领域

应用开发

## 主题

多显示器与高 DPI

## 说明

渲染按像素比、尺寸按逻辑单位、坐标按屏幕。

## 目录

- `desktop/__init__.py`
- `desktop/hidpi.py`：15 个待实现函数，当前全部抛出 `NotImplementedError`
- `tests/test_hidpi.py`：15 个参数化用例
- `conftest.py`：把仓库根目录加入 `sys.path`

## 运行

```bash
python -m pytest -q
```

初始状态：15 个用例全部失败。
