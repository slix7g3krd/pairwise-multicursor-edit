import pytest
import web.multicursor as mod

CASES = [
    ("mce_cursor_set", (1,)),
    ("mce_undo_batch", (1,)),
    ("mce_paste_single", (1,)),
    ("mce_shift_on_edit", (1,)),
    ("mce_scroll_follow", (1,)),
    ("mce_cancel_reflow", (1,)),
    ("load_multicursor", (1,)),
    ("build_multicursor", (1,)),
    ("render_multicursor", (1,)),
    ("validate_multicursor", (1,)),
    ("metrics_multicursor", (1,)),
    ("audit_multicursor", (1,)),
    ("fallback_multicursor", (1,)),
    ("determinism_multicursor", (1,)),
    ("replay_multicursor", (1,)),
]

@pytest.mark.parametrize("fn_name,args", CASES)
def test_contract(fn_name, args):
    fn = getattr(mod, fn_name)
    assert fn(*args) is not None
