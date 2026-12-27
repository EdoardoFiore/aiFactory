"""Ranked repository map: the files and symbols that matter for a request come first."""
from __future__ import annotations

from pathlib import Path

from factory import repomap


def _repo(tmp_path: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        p = tmp_path / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    return tmp_path


def _order(symbols: str) -> list[str]:
    return [line.split(":")[0] for line in symbols.splitlines() if ":" in line and not line.startswith("…")]


def test_without_references_the_order_is_the_path_order(tmp_path):
    root = _repo(tmp_path, {"b.py": "def beta():\n    pass\n", "a.py": "def alpha():\n    pass\n"})
    assert _order(repomap.build(root)["symbols"]) == ["a.py", "b.py"]


def test_the_most_used_file_comes_first(tmp_path):
    root = _repo(tmp_path, {
        "aaa_leaf.py": "def unused_helper():\n    pass\n",
        "core.py": "def compute_total(x):\n    return x\n",
        **{f"user{i}.py": f"from core import compute_total\n\ndef run{i}():\n    return compute_total({i})\n"
           for i in range(3)},
    })
    assert _order(repomap.build(root)["symbols"])[0] == "core.py"


def test_the_request_personalises_the_ranking(tmp_path):
    root = _repo(tmp_path, {
        "core.py": "def compute_total(x):\n    return x\n",
        **{f"user{i}.py": f"from core import compute_total\n\ndef run{i}():\n    return compute_total({i})\n"
           for i in range(3)},
        "zz/invoice.py": "def render_invoice(n):\n    return n\n\ndef other_thing():\n    pass\n",
    })
    by_ident = _order(repomap.build(root, query="fix render_invoice for empty orders")["symbols"])
    assert by_ident[0] == "zz/invoice.py"
    by_stem = _order(repomap.build(root, query="the invoice totals are wrong")["symbols"])
    assert by_stem[0] == "zz/invoice.py"
    # within a file the symbols the ranking reached come before the others
    root2 = _repo(tmp_path / "two", {
        "lib.py": "def first_one():\n    pass\n\ndef second_one():\n    pass\n",
        "app.py": "from lib import second_one\n\ndef main():\n    second_one()\n",
    })
    line = next(x for x in repomap.build(root2)["symbols"].splitlines() if x.startswith("lib.py"))
    assert line == "lib.py: second_one, first_one"


def test_focus_files_pull_what_they_use(tmp_path):
    root = _repo(tmp_path, {
        "a_popular.py": "def popular_name():\n    pass\n",
        **{f"p{i}.py": "from a_popular import popular_name\npopular_name()\n" for i in range(4)},
        "changed.py": "from z_target import target_function\ntarget_function()\n",
        "z_target.py": "def target_function():\n    pass\n",
    })
    order = _order(repomap.build(root, focus=["changed.py"])["symbols"])
    assert order[0] == "z_target.py"


def test_a_budget_cut_drops_the_least_relevant_files(tmp_path):
    files = {f"mod{i:02d}.py": f"def function_number_{i}():\n    pass\n" for i in range(30)}
    files["hub.py"] = "def shared_entry_point():\n    pass\n"
    files.update({f"use{i}.py": "from hub import shared_entry_point\nshared_entry_point()\n" for i in range(3)})
    root = _repo(tmp_path, files)
    out = repomap.build(root, symbol_budget=200)["symbols"]
    assert _order(out)[0] == "hub.py"
    assert "least relevant files left out" in out
    assert len(out.splitlines()) < 12


def test_widely_defined_names_add_no_edges():
    defs = {f"m{i}.py": ["main"] for i in range(30)} | {"x.py": ["specific_name"]}
    refs = {"caller.py": repomap.Counter({"main": 5})} | {f"m{i}.py": repomap.Counter() for i in range(30)}
    order, sym = repomap.rank(defs, refs)
    assert not sym  # "main" is defined in 30 files: a call to it says nothing about which one
    assert order == sorted(order)
