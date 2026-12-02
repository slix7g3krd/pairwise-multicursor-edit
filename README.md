# pairwise-multicursor-edit

## 领域

应用开发

## 主题

多光标编辑与撤销

## 说明

光标按位置集合维护、撤销按编辑批次、位置按变更位移。

## 目录

- `web/__init__.py`
- `web/multicursor.py`：15 个待实现函数，当前全部抛出 `NotImplementedError`
- `tests/test_multicursor.py`：15 个参数化用例
- `conftest.py`：把仓库根目录加入 `sys.path`

## 运行

```bash
python -m pytest -q
```

初始状态：15 个用例全部失败。
