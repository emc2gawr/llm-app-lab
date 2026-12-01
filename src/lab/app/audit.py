"""`lab audit`：在终端里查审计日志。"""

from __future__ import annotations

import argparse
from datetime import datetime

from lab import audit
from lab.app import output as out


def _format_at(raw: str) -> str:
    """把库里的 UTC 时间转成本地时间显示。"""
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return raw
    return parsed.astimezone().strftime("%Y-%m-%d %H:%M:%S")


def run_audit(args: argparse.Namespace) -> int:
    """按条件查审计并打印。"""
    events = audit.query(
        action=getattr(args, "action", None),
        outcome=getattr(args, "outcome", None),
        target_contains=getattr(args, "target", None),
        limit=getattr(args, "limit", audit.DEFAULT_LIMIT),
    )

    path = audit.database_path()
    if not events:
        out.head("审计日志")
        out.info(f"库里没有符合条件的记录。（{path}）")
        return 0

    out.head("审计日志（最新的在前）")
    lines = [
        f"{_format_at(event.at)}  {event.outcome:<6} {event.action:<16} {event.target}"
        + (f"  —— {event.detail}" if event.detail else "")
        for event in events
    ]
    out.detail(lines)
    out.info(f"共列出 {len(events)} 条；库文件：{path}")
    if len(events) >= getattr(args, "limit", audit.DEFAULT_LIMIT):
        out.info("可能还有更老的记录：加大 --limit 或加筛选条件。")
    return 0


def run_audit_stats(args: argparse.Namespace) -> int:
    """按动作分组打总数。"""
    counts = audit.counts()
    out.head("审计统计")
    if not counts:
        out.info(f"库里还没有任何记录。（{audit.database_path()}）")
        return 0
    known = {action: counts.get(action, 0) for action in audit.ACTIONS}
    out.detail([f"{action:<16} {total}" for action, total in known.items()])
    other = {k: v for k, v in counts.items() if k not in audit.ACTIONS}
    if other:
        # 未知动作说明是旧版本写的：显式列出，否则统计总数对不上明细。
        out.warn("库里还有不属于当前动作闭集的记录：")
        out.detail([f"{action:<16} {total}" for action, total in other.items()])
    return 0


__all__ = ["run_audit", "run_audit_stats"]
