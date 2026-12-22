"""Narrow, tool-free Codex suggestions for a reproducible parser defect."""

import ast
from base64 import b64decode, b64encode
from dataclasses import dataclass
from datetime import date
from hashlib import sha256
import json
from pathlib import Path

from project_update_policy import unique_object


ROOT = Path(__file__).resolve().parents[1]
PARSER = "scripts/discovery_aichi.py"
MODEL = "gpt-5.3-codex"
MAX_BYTES = 4096


@dataclass(frozen=True)
class Probe:
    text: str
    expected: list
    incorrect: list

    def test(self):
        return f'''"""Regression coverage for abbreviated endpoints from two calendar years."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import discovery_aichi


class PeriodRegression(unittest.TestCase):
    def test_abbreviations_follow_each_explicit_year(self):
        self.assertEqual(discovery_aichi._events({self.text!r}),
                         {self.expected!r})
'''


def probe_for(evidence):
    """Use only typed dates. No project title, issue body or source HTML enters the prompt."""
    start, end = evidence.period.start, evidence.period.end
    old = evidence.accepted_end
    if not old or start > old or start[:4] != old[:4] or end[4:] != old[4:]:
        return None
    year = end[:4]
    first = {"event": "縦覧期間", "dates": [year + "-03-05", year + "-04-04"]}
    day = date.fromisoformat(start)
    until = date.fromisoformat(old)
    text = (f"縦覧期間 {year}年3月5日から4月4日 "
            f"縦覧期間 {day.year:04d}年{day.month}月{day.day}日から{until.month}月{until.day}日")
    return Probe(text, [first, {"event": "縦覧期間", "dates": [start, old]}],
                 [first, {"event": "縦覧期間", "dates": [start, end]}])


def request(probe):
    schema = {"type": "object", "additionalProperties": False, "required": ["decision", "function"],
              "properties": {"decision": {"type": "string", "enum": ["repair", "review"]},
                             "function": {"type": "string"}}}
    instructions = (ROOT / "AGENTS.md").read_text(encoding="utf-8") + """
対象は scripts/discovery_aichi.py の _date_items(value) だけです。合成した回帰例で、年を
省略した月日の年の引継ぎに明確な実装上の誤りがある場合だけ repair を選びます。
明示年は保存し、略記には直前に明示された年を使い、先行年がなければ推測しません。
順序、正規化後の文字位置、ISO形式の戻り値を保ちます。例外を握りつぶしません。
function には def _date_items(value): で始まる関数1個を返します。新しい依存、
import、内省、外部アクセス、テスト変更、出典の年・月日への決め打ちを禁止します。
既存の定数、日付、正規表現、文字正規化、局所変数だけで解けない場合は review と空文字を返します。"""
    payload = {"source": (ROOT / PARSER).read_text(encoding="utf-8"), "example": probe.text,
               "actual": probe.incorrect, "expected": probe.expected}
    return {"model": MODEL, "store": False, "tools": [], "max_output_tokens": 4096,
            "instructions": instructions, "input": json.dumps(payload, ensure_ascii=False),
            "text": {"format": {"type": "json_schema", "name": "date_parser_repair",
                                "strict": True, "schema": schema}}}


def message(response):
    messages = [m for m in response["output"] if m["type"] != "reasoning"]
    if (response.get("status") != "completed" or len(messages) != 1 or messages[0]["type"] != "message"
            or messages[0]["role"] != "assistant" or len(messages[0]["content"]) != 1
            or messages[0]["content"][0]["type"] != "output_text"):
        raise ValueError("Expected one completed response")
    return json.loads(messages[0]["content"][0]["text"], object_pairs_hook=unique_object)


def suggestion(response):
    reply = message(response)
    if type(reply) is not dict or set(reply) != {"decision", "function"}:
        raise ValueError("Unexpected response")
    if reply["decision"] == "review" and reply["function"] == "":
        return None
    if reply["decision"] != "repair" or type(reply["function"]) is not str:
        raise ValueError("Unexpected decision")
    return reply["function"]


# This syntax filter limits the review surface. Isolation is enforced separately.
GLOBALS = {"_FULL_DATE", "_RELATIVE_DATE", "_DATE_TOKEN", "_ERA_OFFSET", "_date", "date",
           "unicodedata", "int", "len", "enumerate", "sorted"}
ATTRS = {"normalize", "finditer", "group", "groups", "start", "end", "span", "append", "isoformat", "year"}
NODES = (ast.arguments, ast.arg, ast.Assign, ast.For, ast.If, ast.IfExp, ast.Expr, ast.Call, ast.Attribute,
         ast.Compare, ast.BoolOp, ast.UnaryOp, ast.Subscript, ast.Slice, ast.BinOp, ast.List, ast.Tuple,
         ast.Name, ast.Load, ast.Store, ast.Constant, ast.Add, ast.Sub, ast.Lt, ast.LtE, ast.Gt, ast.GtE,
         ast.Is, ast.IsNot, ast.Eq, ast.NotEq, ast.And, ast.Or, ast.Not, ast.Continue, ast.Break, ast.Return)


def replacement(function):
    if not 0 < len(function.encode()) <= MAX_BYTES:
        raise ValueError("Unexpected size")
    tree = ast.parse(function)
    if len(tree.body) != 1 or not isinstance(tree.body[0], ast.FunctionDef):
        raise ValueError("Expected one function")
    fn = tree.body[0]
    if (fn.decorator_list or fn.returns or getattr(fn, "type_params", []) or fn.name != "_date_items"
            or ast.unparse(fn.args) != "value"):
        raise ValueError("Changed signature")
    nodes = list(ast.walk(fn))
    local = {n.id for n in nodes if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)} | {"value"}
    if local & GLOBALS:
        raise ValueError("Rebinding parser globals")
    for node in nodes[1:]:
        if (not isinstance(node, NODES)
                or (isinstance(node, ast.Name) and (node.id not in local | GLOBALS or not node.id.isascii()
                                                  or node.id.startswith("__")))
                or (isinstance(node, (ast.Attribute, ast.Subscript)) and isinstance(node.ctx, ast.Store))
                or (isinstance(node, ast.Attribute) and node.attr not in ATTRS)
                or (isinstance(node, ast.Constant) and node.value not in (None, "NFKC", "元", *range(10)))):
            raise ValueError("Unapproved syntax")
    return ast.unparse(fn)


def encode(function):
    return b64encode(replacement(function).encode()).decode("ascii")


def files(encoded, issue_number, probe):
    if type(issue_number) is not int or issue_number < 1 or len(encoded) > MAX_BYTES * 2:
        raise ValueError("Invalid repair packet")
    function = replacement(b64decode(encoded, validate=True).decode())
    source = (ROOT / PARSER).read_text(encoding="utf-8")
    target, = (node for node in ast.parse(source).body
               if isinstance(node, ast.FunctionDef) and node.name == "_date_items")
    if ast.dump(target) == ast.dump(ast.parse(function).body[0]) or target.decorator_list:
        raise ValueError("No applicable code change")
    lines = source.splitlines(keepends=True)
    lines[target.lineno - 1:target.end_lineno] = [function + "\n"]
    test = f"tests/test_aichi_period_issue_{issue_number}.py"
    if (ROOT / test).exists():
        raise ValueError("Regression test already exists")
    return {PARSER: "".join(lines), test: probe.test()}


def digest(changes):
    return sha256(json.dumps(changes, sort_keys=True).encode()).hexdigest()
