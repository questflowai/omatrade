"""The panel shows an edit to the watchlist before the CLI has made it, so the
two have to agree: Model.js on what it will look like, bin/omatrade on what it is.

Run: python3 -m unittest discover -s tests (needs node; skipped without it)
"""

import json
import random
import shutil
import subprocess
import unittest
from pathlib import Path

from cli import OUTER_ENV, omatrade

MODEL = Path(__file__).resolve().parent.parent / "Model.js"
RUNNER = """
const fs = require("fs"), vm = require("vm")
const model = vm.createContext({})
vm.runInContext(fs.readFileSync(process.argv[1], "utf8").replace(/^\\.pragma library$/m, ""), model)
const lists = JSON.parse(fs.readFileSync(0, "utf8")).map(([name, ...args]) => model[name](...args))
console.log(JSON.stringify(lists))
"""


def run_model(calls):
    out = subprocess.run(["node", "-e", RUNNER, str(MODEL)], input=json.dumps(calls),
                         env=OUTER_ENV, capture_output=True, text=True, check=True).stdout
    return json.loads(out)


def as_watchlist(sections):
    return {"sections": [{"name": sec["name"], "entries": [{"symbol": s} for s in sec["symbols"]]} for sec in sections]}


def as_sections(watchlist):
    return [{"name": sec["name"], "symbols": [e["symbol"] for e in sec["entries"]]} for sec in watchlist["sections"]]


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class PanelEdits(unittest.TestCase):
    def test_what_is_shown_is_what_gets_written(self):
        rng = random.Random(7)
        calls, written = [], []
        for _ in range(400):
            names = rng.sample(["", "Stocks", "Crypto", "Macro"], rng.randint(0, 4))
            symbols = [f"X:S{i}" for i in range(12)]
            rng.shuffle(symbols)
            sections = [{"name": n, "symbols": [symbols.pop() for _ in range(rng.randint(1, 3))]} for n in names]
            # An unnamed section can only be the first: the file has no way to open another.
            sections.sort(key=lambda sec: sec["name"] != "")
            listed = [s for sec in sections for s in sec["symbols"]]
            before = as_watchlist(sections)
            omatrade.write_tv_list(sections)
            edit = rng.choice(["add", "remove", "before", "after", "section"] if len(listed) > 1 else ["add"])
            if edit == "add":
                symbol = rng.choice(listed + symbols)
                omatrade.tv_add(symbol)
                calls.append(["withSymbol", before, {"symbol": symbol}])
            elif edit == "remove":
                symbol = rng.choice(listed)
                omatrade.tv_remove(symbol)
                calls.append(["withoutSymbol", before, symbol])
            elif edit == "section":
                symbol, section = rng.choice(listed), rng.choice(names)
                omatrade.tv_move(symbol, section=section)
                calls.append(["withSymbolMoved", before, symbol, "", False, section])
            else:
                symbol, anchor = rng.sample(listed, 2)
                omatrade.tv_move(symbol, **{edit: anchor})
                calls.append(["withSymbolMoved", before, symbol, anchor, edit == "after"])
            written.append(omatrade.tv_sections()[0])
        for call, shown, real in zip(calls, run_model(calls), written):
            # Null is "nothing to change": the list stays as it was.
            self.assertEqual(as_sections(shown or call[1]), real, call)

    def test_the_selection_follows_its_row(self):
        head = {"header": True, "name": "Stocks"}
        a, b, c = ({"symbol": s} for s in "abc")
        self.assertEqual(run_model([
            ["follow", [head, c, a, b], "b", 2],   # a row was added above it
            ["follow", [head, a, c], "b", 2],      # it is gone: the row in its place
            ["follow", [head, a], "b", 2],         # nothing in its place: the one above
            ["follow", [head, a, head, c], "b", 2],
            ["follow", [], "b", 2],
            ["follow", [{"id": "new"}, {"id": "n1"}], "n1", 0],
        ]), [3, 2, 1, 1, -1, 1])

    def test_errors_show_their_last_line(self):
        trace = "Traceback (most recent call last):\n  File x\nKeyError: 'id'\n"
        self.assertEqual(run_model([["lastLine", trace], ["lastLine", ""], ["lastLine", None]]), ["KeyError: 'id'", "", ""])


if __name__ == "__main__":
    unittest.main()
