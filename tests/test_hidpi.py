import pytest
import desktop.hidpi as mod

CASES = [
    ("dpi_pixel_ratio", (1,)),
    ("dpi_logical_unit", (1,)),
    ("dpi_capture_physical", (1,)),
    ("dpi_layout_recalc", (1,)),
    ("dpi_screen_coord", (1,)),
    ("dpi_switch_event", (1,)),
    ("load_hidpi", (1,)),
    ("build_hidpi", (1,)),
    ("render_hidpi", (1,)),
    ("validate_hidpi", (1,)),
    ("metrics_hidpi", (1,)),
    ("audit_hidpi", (1,)),
    ("fallback_hidpi", (1,)),
    ("determinism_hidpi", (1,)),
    ("replay_hidpi", (1,)),
]

@pytest.mark.parametrize("fn_name,args", CASES)
def test_contract(fn_name, args):
    fn = getattr(mod, fn_name)
    assert fn(*args) is not None
