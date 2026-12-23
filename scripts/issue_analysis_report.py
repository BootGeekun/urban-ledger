"""Validate and format a public diagnosis. Model text is always plain, single-line data."""

from datetime import datetime
from decimal import Decimal
import re
import unicodedata

from issue_analysis_admission import JST


MODEL = "gpt-6.3-astra"
OUTPUT_LIMIT = 8192
CATEGORIES = {
    "access_denied": "アクセス拒否", "transient": "一時的なエラー",
    "authentication": "認証", "source_format": "配布形式", "data_quality": "データ品質",
    "scheduler": "定期起動", "pipeline": "処理工程", "unknown": "未特定",
}
FIELDS = {
    "category": {"type": "string", "enum": list(CATEGORIES)},
    "impact": {"type": "string", "description": "観測から考えられる影響と限界"},
    "hypothesis": {"type": "string", "description": "原因の候補とその根拠"},
    "uncertain": {"type": "string", "description": "断定できないこと"},
    "checks": {"type": "array", "items": {"type": "string"}, "minItems": 2, "maxItems": 3},
}
# The prompt never receives credentials or raw logs. Also reject active markup,
# references, workflow commands, and credential-like strings at both boundaries.
UNSAFE = re.compile(
    r"[@<>#\[\]{}]|::|&(?:[a-z]+|#\d+);|(?:https?|ftp|data|javascript|mailto):|www\."
    r"|(?:gh[pousr]_|github_pat_|sk-(?:proj-|svcacct-)?)[a-z0-9_-]{8,}"
    r"|bearer\s+[a-z0-9_.~+/-]+|-----BEGIN |(?:password|token|secret|api[_-]?key)\s*[:=]\s*\S+"
    r"|[a-z0-9_+/=-]{48,}", re.IGNORECASE | re.ASCII,
)
TOKEN_FIELDS = {"input_tokens", "cached_tokens", "output_tokens", "reasoning_tokens"}


def observation(facts):
    """Only the verified GitHub record supplies the factual section of a report."""
    when = datetime.fromisoformat(facts["failed_at"]).astimezone(JST).strftime("%Y年%m月%d日 %H:%M:%S")
    labels = facts["observations"]
    cause = facts["cause"]
    codes = [] if cause.startswith("http-") and labels.get("http_status") else [cause]
    if "http_status" in labels:
        codes.append(f"HTTP {labels['http_status']}")
    if "exit_code" in labels:
        codes.append(f"終了コード {labels['exit_code']}")
    if labels.get("publisher_error") == "publisher-private-key-input-empty":
        codes.append("公開用アプリの秘密鍵入力が空")
    if labels.get("scheduler_error") == "reservation-unconfirmed-no-resend":
        codes.append("予約を確認できず即時再送を見送り")
    if labels.get("archive_match") == "same-slot-digest":
        codes.append("更新候補のハッシュが同じ対象の保管済み原本と一致")
    if labels.get("submission_step") == "skipped":
        codes.append("提出処理をスキップ")
    return (f"{when}（日本時間）に {facts['source']} の {facts['stage']} / {facts['step']} で"
            f"失敗を検出しました（{'、'.join(codes)}）。")


def validate_report(report):
    if (not isinstance(report, dict) or report.keys() != FIELDS.keys() | {"observed"}
            or not isinstance(report["category"], str) or report["category"] not in CATEGORIES
            or not isinstance(report["checks"], list) or not 2 <= len(report["checks"]) <= 3):
        raise ValueError("Invalid report")
    values = [v for k, v in report.items() if k != "checks"] + report["checks"]
    for value in values:
        if not isinstance(value, str) or not value.strip() or len(value) > 600:
            raise ValueError("Invalid report content")
        plain = unicodedata.normalize("NFKC", value)
        if not plain.isprintable() or UNSAFE.search(plain):
            raise ValueError("Unsafe report content")


def estimate_usd(usage):
    """Standard short-context USD per million. Reasoning is already part of output."""
    if (not isinstance(usage, dict) or usage.keys() != TOKEN_FIELDS
            or any(type(n) is not int or n < 0 for n in usage.values())
            or not usage["cached_tokens"] <= usage["input_tokens"] <= 10_000
            or not usage["reasoning_tokens"] <= usage["output_tokens"] <= OUTPUT_LIMIT):
        raise ValueError("Invalid token accounting")
    cached = usage["cached_tokens"]
    regular = usage["input_tokens"] - cached
    total = regular * 8 + cached * Decimal("0.40") + usage["output_tokens"] * 40
    return format(total / 1_000_000, "f")


def _text(value):
    return re.sub(r"([\\`*_~|])", r"\\\1", value.strip())


def render_report(report, usage):
    validate_report(report)
    cost = estimate_usd(usage)
    lines = [
        f"### AIによる一次診断（{CATEGORIES[report['category']]}）", "",
        f"**失敗時の記録**　{_text(report['observed'])}", "",
        f"**影響の見立て**　{_text(report['impact'])}", "",
        f"**原因の候補**　{_text(report['hypothesis'])}", "",
        f"**未確認の点**　{_text(report['uncertain'])}", "",
        "#### 次に確認すること", "",
    ]
    lines.extend(f"{i}. {_text(check)}" for i, check in enumerate(report["checks"], 1))
    lines.extend([
        "", "起票時の記録に基づく推定を含みます。対応前に元のジョブと照合してください。",
        "", f"`{MODEL}` · 入力 {usage['input_tokens']:,}（キャッシュ {usage['cached_tokens']:,}）"
        f" · 出力 {usage['output_tokens']:,}（推論 {usage['reasoning_tokens']:,} を含む）"
        f" トークン · 概算 ${cost}",
    ])
    return "\n".join(lines)
