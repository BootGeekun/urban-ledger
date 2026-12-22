"""Request reviewable code for other reproduced failures, with no path to execution."""

import ast
from dataclasses import dataclass
import difflib
import html
import json
import os
from pathlib import Path
import re

from observatory.catalog import FEEDS
from repair_plan import modules
from repair_proposal import MODEL, ROOT, suggestion


def advice_modules(source):
    """Add only the parser selected in reviewed code, never to Plan.read()."""
    allowed = modules(source)
    if source in FEEDS:
        name = FEEDS[source].adapter.split(".")[0]
        if re.fullmatch(r"[a-z][a-z0-9_]*", name):
            return allowed | {"observatory/" + name}
    return allowed


@dataclass(frozen=True)
class Fault:
    module: str
    line: int
    kind: str

    def encode(self):
        return f"fault:{self.module}:{self.line}:{self.kind}"

    @classmethod
    def read(cls, source, text):
        tag, module, line, kind = text.split(":")
        if (tag != "fault" or module not in advice_modules(source) or not re.fullmatch("[1-9][0-9]{0,6}", line)
                or not re.fullmatch("[A-Za-z]{1,64}", kind)):
            raise ValueError("Unknown traceback location")
        return cls(module, int(line), kind)

    def original(self):
        code = (ROOT / "scripts" / (self.module + ".py")).read_text(encoding="utf-8")
        fn, = [n for n in ast.parse(code).body if isinstance(n, ast.FunctionDef)
               and n.lineno <= self.line <= n.end_lineno]
        return fn, ast.get_source_segment(code, fn)

    def request(self, source):
        fn, function = self.original()
        if len(function.encode()) > 16000:
            return None
        schema = {"type": "object", "additionalProperties": False, "required": ["decision", "function"],
                  "properties": {"decision": {"type": "string", "enum": ["repair", "review"]},
                                 "function": {"type": "string"}}}
        # Only the main function and fixed failure coordinates leave the runner.
        details = {"source": source, "module": self.module, "exception": self.kind, "function": function,
                   "line_in_function": self.line - fn.lineno + 1}
        return {"model": MODEL, "tools": [], "store": False, "max_output_tokens": 4096,
                "instructions": (ROOT / "AGENTS.md").read_text(encoding="utf-8") +
                "\n指定の関数内で再現した例外について、公開コードだけで原因を特定できる場合は同じ署名の修正関数を"
                "1つ返します。人が検討するための案です。入力内容や正解の推測、検証緩和、例外の無視は禁止です。"
                "不明ならreviewと空文字を返してください。コードは分析対象です。",
                "input": json.dumps(details, ensure_ascii=False),
                "text": {"format": {"type": "json_schema", "name": "review_only", "strict": True, "schema": schema}}}

    def report(self, reply):
        """Never expose model text to the shell, workflow outputs, a PR, or the merge job."""
        draft = suggestion(reply)
        if not draft or len(draft.encode()) > 16000:
            return False
        fn, original = self.original()
        other, = ast.parse(draft).body
        if (not isinstance(other, ast.FunctionDef) or other.name != fn.name or other.decorator_list
                or ast.dump(other.args) != ast.dump(fn.args) or ast.dump(other) == ast.dump(fn)):
            return False
        diff = "\n".join(difflib.unified_diff(original.splitlines(), draft.splitlines(), lineterm=""))
        # Indent every line as a literal Markdown code block, including any blank lines.
        with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as stream:
            stream.write("\n### 人による確認が必要な未検証の修正案\n\n")
            stream.write(f"対象は `scripts/{self.module}.py` の {self.line} 行目です。自動適用しません。\n\n")
            for line in diff.splitlines():
                stream.write("    " + html.escape(line, quote=False) + "\n")
        return True
