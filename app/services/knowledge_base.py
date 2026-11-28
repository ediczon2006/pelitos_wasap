"""Loader and business-hours evaluator for editable knowledge/business.md."""

from __future__ import annotations

import re
from datetime import datetime
from datetime import time as dt_time
from pathlib import Path
from zoneinfo import ZoneInfo

HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
SECTION_HEADER_RE = re.compile(r"^##\s+(.+?)\s*$", re.MULTILINE)

DAY_MAP = {
    "mon": 0,
    "tue": 1,
    "wed": 2,
    "thu": 3,
    "fri": 4,
    "sat": 5,
    "sun": 6,
}


class KnowledgeBaseService:
    """Hot-reloads knowledge/business.md, strips HTML comments, and checks business hours."""

    def __init__(
        self,
        kb_path: Path,
        timezone_name: str = "America/Lima",
        hours_schedule: str = "mon-sat:08:00-20:00",
    ) -> None:
        self.kb_path = kb_path
        self.timezone_name = timezone_name
        self.hours_schedule = hours_schedule
        self._cached_mtime: float = -1.0
        self._cached_clean_markdown: str = ""
        self._cached_sections: dict[str, str] = {}

    def _reload_if_needed(self) -> None:
        if not self.kb_path.exists():
            self._cached_clean_markdown = ""
            self._cached_sections = {}
            return

        stat = self.kb_path.stat()
        if stat.st_mtime == self._cached_mtime:
            return

        raw = self.kb_path.read_text(encoding="utf-8")
        without_comments = HTML_COMMENT_RE.sub("", raw)
        sections: dict[str, str] = {}

        matches = list(SECTION_HEADER_RE.finditer(without_comments))
        for idx, match in enumerate(matches):
            title = match.group(1).strip()
            start = match.end()
            end = matches[idx + 1].start() if idx + 1 < len(matches) else len(without_comments)
            content = without_comments[start:end].strip()
            sections[title.lower()] = content

        self._cached_mtime = stat.st_mtime
        self._cached_clean_markdown = without_comments.strip()
        self._cached_sections = sections

    def get_clean_markdown(self) -> str:
        self._reload_if_needed()
        return self._cached_clean_markdown

    def get_sections(self) -> dict[str, str]:
        self._reload_if_needed()
        return dict(self._cached_sections)

    def get_empty_sections(self) -> list[str]:
        sections = self.get_sections()
        return [title for title, body in sections.items() if not body.strip()]

    def has_content_for_topic(self, topic_keywords: list[str]) -> bool:
        sections = self.get_sections()
        for title, body in sections.items():
            if any(kw in title for kw in topic_keywords) and body.strip():
                return True
        return False

    def get_business_name(self) -> str:
        sections = self.get_sections()
        for title, body in sections.items():
            if "nombre del negocio" in title and body.strip():
                return body.splitlines()[0].strip(" -*#")
        return "nuestro equipo de atención"

    def is_within_business_hours(self, now: datetime | None = None) -> bool:
        """
        Evaluate schedule rules like 'mon-sat:08:00-20:00;sun:09:00-13:00'
        in the configured business timezone (default America/Lima).
        """
        if not self.hours_schedule or self.hours_schedule.strip().lower() in {"24/7", "always"}:
            return True

        tz = ZoneInfo(self.timezone_name)
        current = now.astimezone(tz) if now else datetime.now(tz)
        weekday = current.weekday()
        current_time = current.time()

        for rule in self.hours_schedule.split(";"):
            rule = rule.strip()
            if not rule or ":" not in rule:
                continue
            days_part, hours_part = rule.split(":", 1)
            if "-" not in hours_part:
                continue
            start_str, end_str = hours_part.split("-", 1)
            try:
                sh, sm = [int(x) for x in start_str.strip().split(":")]
                eh, em = [int(x) for x in end_str.strip().split(":")]
                start_t = dt_time(sh, sm)
                end_t = dt_time(eh, em)
            except ValueError:
                continue

            allowed_days = self._expand_days(days_part.strip().lower())
            if weekday in allowed_days and start_t <= current_time <= end_t:
                return True

        return False

    @staticmethod
    def _expand_days(days_expr: str) -> set[int]:
        days: set[int] = set()
        for token in days_expr.split(","):
            token = token.strip()
            if "-" in token:
                d_start, d_end = token.split("-", 1)
                if d_start in DAY_MAP and d_end in DAY_MAP:
                    s_idx, e_idx = DAY_MAP[d_start], DAY_MAP[d_end]
                    if s_idx <= e_idx:
                        days.update(range(s_idx, e_idx + 1))
            elif token in DAY_MAP:
                days.add(DAY_MAP[token])
        return days
