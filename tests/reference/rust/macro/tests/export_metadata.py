"""Regenerate the static formula catalog from source literals. No snapshot or observation data."""
import ast
import json
from pathlib import Path

crate = Path(__file__).resolve().parents[1]
source = crate.parents[1] / "src" / "macro"
def tree(name):
    return ast.parse((source / (name + ".py")).read_text(encoding="utf-8"))

catalog = next(ast.literal_eval(item.value) for item in tree("methodology").body
               if isinstance(item, ast.AnnAssign) and item.target.id == "METHODOLOGY")
del catalog["yen_carry"]  # The live yen model assembles its own formulae.
for file in ("yen_carry", "composite"):
    for fn in tree(file).body:
        if not isinstance(fn, ast.FunctionDef):
            continue
        for item in ast.walk(fn):
            if not isinstance(item, ast.Dict):
                continue
            fields = {k.value: v for k,v in zip(item.keys,item.values) if isinstance(k, ast.Constant)}
            if "formulae" not in fields:
                continue
            name = fn.name.strip("_").removesuffix("_component")
            entry = {}
            for k,v in fields.items():
                if k in ("parameters","configured_weights"):
                    continue
                if k == "formulae":
                    entry[k] = [ast.literal_eval(x) for x in v.elts if isinstance(x,ast.Dict)] if isinstance(v,ast.List) else []
                else:
                    entry[k] = ast.literal_eval(v)
            catalog[name] = entry
catalog["volatility"]["formulae"] = [catalog["fx"]["formulae"][1]]
(crate / "src/methodology.json").write_text(json.dumps(catalog,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
