"""多光标编辑核心模块。

针对六类缺陷的修复策略：
- 光标按位置集合维护：光标始终有序、去重、收敛在文档范围内（mce_cursor_set）
- 撤销按编辑批次：一次操作产生的全部修改作为一个批次整体撤销/重做（mce_undo_batch）
- 粘贴按单点展开：整段剪贴板内容在每个光标处完整展开，而不是逐行分发（mce_paste_single）
- 位置按变更位移：编辑发生后，其余光标按文本增量平移（mce_shift_on_edit）
- 可见按滚动跟随：滚动位置跟随主光标，保证其落在可视区内（mce_scroll_follow）
- 取消按重排：取消一个光标后，剩余光标重新排序去重并与文档保持一致（mce_cancel_reflow）
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace


@dataclass(frozen=True, order=True)
class Position:
    """文档位置（行、列，均从 0 开始）。"""

    line: int = 0
    col: int = 0


@dataclass(frozen=True)
class Edit:
    """一次原子修改：在 pos 处删除 delete_len 个字符并插入 text。"""

    pos: Position
    delete_len: int = 0
    text: str = ""

    @property
    def delta(self) -> int:
        return len(self.text) - self.delete_len


@dataclass
class EditorState:
    """编辑器状态：文本行、光标集合、滚动位置与撤销/重做栈。"""

    lines: list = field(default_factory=lambda: [""])
    cursors: tuple = (Position(),)
    scroll: int = 0
    height: int = 8
    undo_stack: list = field(default_factory=list)
    redo_stack: list = field(default_factory=list)


# ---------------------------------------------------------------------------
# 位置换算
# ---------------------------------------------------------------------------

def _offset(lines, pos) -> int:
    """把 (行, 列) 换算为整篇文档的字符偏移，越界收敛。"""
    line = max(0, min(pos.line, len(lines) - 1))
    col = max(0, min(pos.col, len(lines[line])))
    return sum(len(l) + 1 for l in lines[:line]) + col


def _position(lines, offset: int) -> Position:
    """把字符偏移换算回 (行, 列)，越界收敛。"""
    remaining = max(0, offset)
    for i, line in enumerate(lines):
        if remaining <= len(line):
            return Position(i, remaining)
        remaining -= len(line) + 1
    return Position(len(lines) - 1, len(lines[-1]))


def _normalize_cursors(lines, cursors) -> tuple:
    """光标按位置集合维护：排序、去重、越界收敛，至少保留一个。"""
    seen = set()
    out = []
    for c in sorted(cursors):
        line = max(0, min(c.line, len(lines) - 1))
        col = max(0, min(c.col, len(lines[line])))
        p = Position(line, col)
        if p not in seen:
            seen.add(p)
            out.append(p)
    if not out:
        out = [Position(0, 0)]
    return tuple(out)


# ---------------------------------------------------------------------------
# 编辑应用与位移
# ---------------------------------------------------------------------------

def _apply_edits(lines, edits):
    """应用一批编辑（按文档位置从后往前，互不干扰）。

    返回 (新行, 反向编辑列表, 位移区间)。位移区间元素为
    (起始偏移, 删除长度, 插入长度)，供光标位移使用。
    """
    text = "\n".join(lines)
    spans = []
    for e in edits:
        start = _offset(lines, e.pos)
        spans.append((start, e.delete_len, e.text))
    # 同一位置的多处编辑合并为一次，避免互相覆盖
    merged = {}
    for start, dlen, ins in spans:
        if start in merged:
            od, oi = merged[start]
            merged[start] = (max(od, dlen), oi + ins)
        else:
            merged[start] = (dlen, ins)
    ordered = sorted(merged.items(), key=lambda kv: kv[0], reverse=True)
    inverse = []
    shift_spans = []
    for start, (dlen, ins) in ordered:
        removed = text[start:start + dlen]
        text = text[:start] + ins + text[start + dlen:]
        inverse.append(Edit(_position(lines, start), len(ins), removed))
        shift_spans.append((start, dlen, len(ins)))
    inverse.reverse()
    shift_spans.sort()
    return text.split("\n"), inverse, shift_spans


def _shift_offset(off: int, shift_spans) -> int:
    """按变更位移：把旧偏移映射到编辑后的新偏移。"""
    delta = 0
    for start, dlen, ilen in shift_spans:
        if off < start:
            break
        if off <= start + dlen:
            # 落在被替换区间（或插入点）上的光标，收敛到插入内容末尾
            return start + delta + ilen
        delta += ilen - dlen
    return off + delta


def _shift_cursors(old_lines, new_lines, cursors, shift_spans) -> tuple:
    return tuple(
        _position(new_lines, _shift_offset(_offset(old_lines, c), shift_spans))
        for c in cursors
    )


def _coerce_edit(edit) -> Edit:
    if isinstance(edit, Edit):
        return edit
    if isinstance(edit, dict):
        pos = edit.get("pos", (0, 0))
        pos = pos if isinstance(pos, Position) else Position(*pos)
        return Edit(pos, int(edit.get("delete_len", 0)), str(edit.get("text", "")))
    if isinstance(edit, (tuple, list)) and len(edit) == 3:
        pos = edit[0] if isinstance(edit[0], Position) else Position(*edit[0])
        return Edit(pos, int(edit[1]), str(edit[2]))
    raise TypeError(f"无法识别的编辑: {edit!r}")


def _coerce_state(obj) -> EditorState:
    """把 int / str / dict / EditorState 统一转换为 EditorState。"""
    if isinstance(obj, EditorState):
        return obj
    if isinstance(obj, str):
        return EditorState(lines=obj.split("\n") or [""])
    if isinstance(obj, dict):
        cursors = tuple(
            p if isinstance(p, Position) else Position(*p)
            for p in obj.get("cursors", [(0, 0)])
        )
        return EditorState(
            lines=[str(l) for l in obj.get("lines", [""])] or [""],
            cursors=cursors or (Position(),),
            scroll=int(obj.get("scroll", 0)),
            height=max(1, int(obj.get("height", 8))),
        )
    if isinstance(obj, int):
        n = max(1, obj)
        return EditorState(lines=[f"line {i}" for i in range(n)])
    return EditorState()


# ---------------------------------------------------------------------------
# 六个核心修复点
# ---------------------------------------------------------------------------

def mce_cursor_set(state, positions=None):
    """光标按位置集合维护：设置或归一化光标集合（有序、去重、收敛）。"""
    state = _coerce_state(state)
    if positions is None:
        cursors = state.cursors
    else:
        cursors = tuple(
            p if isinstance(p, Position) else Position(*p) for p in positions
        )
    return replace(state, cursors=_normalize_cursors(state.lines, cursors))


def mce_undo_batch(state, edits=None):
    """撤销按编辑批次。

    - 传入 edits：把这一批编辑作为整体应用，并作为一个撤销单元入栈；
    - 不传 edits：弹出最近一个批次，整体回退（批次内所有修改一起撤销）。
    """
    state = _coerce_state(state)
    if edits is not None:
        edits = [_coerce_edit(e) for e in edits]
        if not edits:
            return state
        new_lines, inverse, shift_spans = _apply_edits(state.lines, edits)
        cursors = _normalize_cursors(
            new_lines,
            _shift_cursors(state.lines, new_lines, state.cursors, shift_spans),
        )
        batch = {
            "edits": edits,
            "inverse": inverse,
            "before": state.cursors,
            "after": cursors,
        }
        return replace(
            state,
            lines=new_lines,
            cursors=cursors,
            undo_stack=state.undo_stack + [batch],
            redo_stack=[],
        )
    if not state.undo_stack:
        return state
    batch = state.undo_stack[-1]
    new_lines, _, _ = _apply_edits(state.lines, batch["inverse"])
    return replace(
        state,
        lines=new_lines,
        cursors=_normalize_cursors(new_lines, batch["before"]),
        undo_stack=state.undo_stack[:-1],
        redo_stack=state.redo_stack + [batch],
    )


def mce_paste_single(state, text=None):
    """粘贴按单点展开：整段内容在每个光标处完整插入，作为一个撤销批次。"""
    state = _coerce_state(state)
    if text is None:
        text = ""
    text = str(text)
    if not text:
        return state
    edits = [Edit(pos=c, delete_len=0, text=text) for c in state.cursors]
    return mce_undo_batch(state, edits)


def mce_shift_on_edit(state, edit=None):
    """位置按变更位移：应用编辑，其余光标按文本增量平移。"""
    state = _coerce_state(state)
    if edit is None:
        edit = Edit(pos=state.cursors[0], delete_len=0, text="x")
    if isinstance(edit, (list, tuple)) and edit and not isinstance(edit[0], (int, str)):
        edits = [_coerce_edit(e) for e in edit]
    else:
        edits = [_coerce_edit(edit)]
    return mce_undo_batch(state, edits)


def mce_scroll_follow(state):
    """可见按滚动跟随：调整滚动位置，使主光标落在可视区内。"""
    state = _coerce_state(state)
    cur = state.cursors[0]
    scroll = state.scroll
    if cur.line < scroll:
        scroll = cur.line
    elif cur.line >= scroll + state.height:
        scroll = cur.line - state.height + 1
    scroll = max(0, min(scroll, max(0, len(state.lines) - 1)))
    return replace(state, scroll=scroll)


def mce_cancel_reflow(state, index=None):
    """取消按重排：移除一个光标后，剩余光标重新排序去重并保持有效。"""
    state = _coerce_state(state)
    if not state.cursors:
        return replace(state, cursors=(Position(),))
    if index is None:
        index = len(state.cursors) - 1
    index = max(0, min(int(index), len(state.cursors) - 1))
    anchor = state.cursors[index]
    remaining = [c for i, c in enumerate(state.cursors) if i != index]
    if not remaining:
        remaining = [anchor]
    return replace(state, cursors=_normalize_cursors(state.lines, remaining))


# ---------------------------------------------------------------------------
# 加载 / 构建 / 渲染
# ---------------------------------------------------------------------------

def load_multicursor(source):
    """从 int / str / dict / EditorState 加载状态，并归一化光标集合。"""
    return mce_cursor_set(_coerce_state(source))


def build_multicursor(spec):
    """按规格构建编辑器状态；int 表示行数（每行行首一个演示光标）。"""
    state = _coerce_state(spec)
    if isinstance(spec, int):
        n = max(1, spec)
        state = replace(
            state, cursors=tuple(Position(i, 0) for i in range(n))
        )
    return mce_scroll_follow(mce_cursor_set(state))


def render_multicursor(state):
    """把状态渲染为文本：光标处以 '|' 标出，可视区行前缀 '>'。"""
    state = _coerce_state(state)
    by_line = {}
    for c in state.cursors:
        by_line.setdefault(c.line, set()).add(c.col)
    out = []
    for i, line in enumerate(state.lines):
        for col in sorted(by_line.get(i, ()), reverse=True):
            line = line[:col] + "|" + line[col:]
        visible = state.scroll <= i < state.scroll + state.height
        out.append(("> " if visible else "  ") + line)
    return "\n".join(out)


# ---------------------------------------------------------------------------
# 校验 / 指标 / 审计 / 兜底 / 确定性 / 回放
# ---------------------------------------------------------------------------

def validate_multicursor(state):
    """校验状态不变量，返回 {"ok": bool, "problems": [...]}。"""
    state = _coerce_state(state)
    problems = []
    if state.height <= 0:
        problems.append("可视高度必须为正")
    if not state.cursors:
        problems.append("至少需要一个光标")
    elif tuple(sorted(set(state.cursors))) != tuple(state.cursors):
        problems.append("光标未按位置集合维护（需有序且去重）")
    for c in state.cursors:
        if not (0 <= c.line < len(state.lines)):
            problems.append(f"光标行越界: {c}")
        elif not (0 <= c.col <= len(state.lines[c.line])):
            problems.append(f"光标列越界: {c}")
    if not (0 <= state.scroll <= max(0, len(state.lines) - 1)):
        problems.append(f"滚动位置越界: {state.scroll}")
    return {"ok": not problems, "problems": problems}


def metrics_multicursor(state):
    """返回状态指标：光标数、行数、撤销深度、可见光标数等。"""
    state = _coerce_state(state)
    return {
        "cursors": len(state.cursors),
        "lines": len(state.lines),
        "chars": sum(len(l) for l in state.lines),
        "undo_depth": len(state.undo_stack),
        "redo_depth": len(state.redo_stack),
        "scroll": state.scroll,
        "visible_cursors": sum(
            1 for c in state.cursors
            if state.scroll <= c.line < state.scroll + state.height
        ),
    }


def fallback_multicursor(state):
    """兜底：状态合法则原样返回，否则修复为合法状态。"""
    state = _coerce_state(state)
    if validate_multicursor(state)["ok"]:
        return state
    return mce_scroll_follow(replace(
        state,
        cursors=_normalize_cursors(state.lines, state.cursors),
        height=max(1, state.height),
    ))


def determinism_multicursor(state):
    """确定性：同一状态执行固定操作序列两次，结果必须一致。"""
    state = _coerce_state(state)

    def run():
        s = mce_paste_single(state, "ab")
        s = mce_shift_on_edit(s, Edit(Position(0, 0), 0, ">>"))
        s = mce_undo_batch(s)
        s = mce_cancel_reflow(s)
        return render_multicursor(mce_scroll_follow(s))

    first, second = run(), run()
    return {"deterministic": first == second, "output": first}


def audit_multicursor(state):
    """审计：汇总校验、指标与确定性检查结果。"""
    state = _coerce_state(state)
    report = validate_multicursor(state)
    det = determinism_multicursor(state)
    return {
        "ok": report["ok"] and det["deterministic"],
        "validate": report,
        "metrics": metrics_multicursor(state),
        "deterministic": det["deterministic"],
    }


def replay_multicursor(history):
    """回放：从初始状态依次应用操作序列，返回最终状态。

    支持的操作：cursors / paste / edit / undo / cancel / scroll。
    传入非序列时按状态源处理，直接返回加载后的状态。
    """
    if not isinstance(history, (list, tuple)):
        return _coerce_state(history)
    state = EditorState()
    for step in history:
        if not isinstance(step, dict):
            continue
        op = step.get("op")
        if op == "cursors":
            state = mce_cursor_set(state, step.get("positions", []))
        elif op == "paste":
            state = mce_paste_single(state, step.get("text", ""))
        elif op == "edit":
            state = mce_shift_on_edit(state, step.get("edit"))
        elif op == "undo":
            state = mce_undo_batch(state)
        elif op == "cancel":
            state = mce_cancel_reflow(state, step.get("index"))
        elif op == "scroll":
            state = mce_scroll_follow(state)
    return state
