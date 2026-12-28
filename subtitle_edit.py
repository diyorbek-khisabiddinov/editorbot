"""Telegram draft for correcting the timed transcript of a completed edit."""

from __future__ import annotations

import html
import secrets
import time
from dataclasses import dataclass, field, replace

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from editor import CaptionPlan, Sentence, apply_text_corrections, split_sentences
from i18n import t

PAGE_SIZE = 6
MAX_CHARS = 240
MAX_WORDS = 20


def timestamp(seconds: float) -> str:
    minutes, remainder = divmod(round(seconds * 10), 600)
    return f"{minutes:02d}:{remainder // 10:02d}.{remainder % 10}"


@dataclass
class SubtitleDraft:
    job_id: int
    plan: CaptionPlan
    lang: str
    lines: list[Sentence] = field(init=False)
    changes: dict[int, str] = field(default_factory=dict)
    page: int = 0
    selected: int | None = None
    message_id: int = 0
    token: str = field(default_factory=lambda: secrets.token_urlsafe(6))
    updated: float = field(default_factory=time.monotonic)
    busy: bool = False

    def __post_init__(self) -> None:
        self.lines = split_sentences(self.plan.words, max_words=10)

    def next_panel(self) -> SubtitleDraft:
        """Only switch to this state once Telegram has shown the new panel."""
        return replace(
            self, changes=self.changes.copy(), busy=False, updated=time.monotonic(), token=secrets.token_urlsafe(6)
        )

    def fix(self, changes: dict[int, str]) -> int | None:
        """Several corrections at once, from the app. None: all fit; otherwise the line that doesn't."""
        for index, text in changes.items():
            self.selected = index if 0 <= index < len(self.lines) else None
            if not self.correct(text):
                self.selected = None
                return index
        return None

    def text(self, index: int) -> str:
        return self.changes.get(index, self.lines[index].text)

    def correct(self, text: str) -> bool:
        index = self.selected
        if index is None:
            return False
        text = " ".join(text.split())
        if not text or len(text) > MAX_CHARS or len(text.split()) > MAX_WORDS:
            return False
        line = self.lines[index]
        # Check that even a split/merge can be represented on this time span.
        words = apply_text_corrections(list(line.words), text)
        if " ".join(w.text for w in words) != text:
            return False
        if text == line.text:
            self.changes.pop(index, None)
        else:
            self.changes[index] = text
        self.selected = None
        return True

    def corrected_plan(self) -> CaptionPlan:
        # Each revision starts with measured words, including when a line is edited twice.
        words = []
        for index, line in enumerate(self.lines):
            if index in self.changes:
                words.extend(apply_text_corrections(list(line.words), self.changes[index]))
            else:
                words.extend(line.words)
        return replace(self.plan, words=words)

    def navigate(self, action: str) -> bool:
        kind, _, value = action.partition(":")
        if kind == "page" and value.isdecimal() and int(value) * PAGE_SIZE < len(self.lines):
            self.page = int(value)
        elif kind == "line" and value.isdecimal() and int(value) < len(self.lines):
            self.selected = int(value)
            return True
        elif action == "undo" and self.selected is not None:
            self.changes.pop(self.selected, None)
        elif action != "back":
            return False
        self.selected = None
        return True

    def panel(self) -> tuple[str, InlineKeyboardMarkup]:
        lang = self.lang

        def button(label: str, action: str) -> InlineKeyboardButton:
            return InlineKeyboardButton(text=label, callback_data=f"sd:{self.token}:{action}")

        rows = []
        if self.selected is not None:
            i = self.selected
            line = self.lines[i]
            body = [
                f"<b>{t(lang, 'subedit.open')}</b> · {timestamp(line.start)}–{timestamp(line.end)}",
                f"<code>{html.escape(self.text(i)[:1500])}</code>",
                t(lang, "subedit.prompt"),
            ]
            if i in self.changes:
                rows.append([button(t(lang, "subedit.undo"), "undo")])
            rows.append([button(t(lang, "btn.back"), "back")])
        else:
            pages = (len(self.lines) + PAGE_SIZE - 1) // PAGE_SIZE
            body = [f"<b>{t(lang, 'subedit.open')}</b> · {self.page + 1}/{pages}", t(lang, "subedit.pick")]
            first = self.page * PAGE_SIZE
            picks = []
            for i in range(first, min(first + PAGE_SIZE, len(self.lines))):
                mark = "✓ " if i in self.changes else ""
                label = f"{mark}{i + 1}"
                text = self.text(i)
                preview = text if len(text) <= MAX_CHARS else text[:MAX_CHARS] + "…"
                body.append(f"<b>{label}</b> · {timestamp(self.lines[i].start)}  {html.escape(preview)}")
                picks.append(button(label, f"line:{i}"))
            rows.append(picks)
            nav = []
            if self.page:
                nav.append(button("◀️", f"page:{self.page - 1}"))
            if self.page + 1 < pages:
                nav.append(button("▶️", f"page:{self.page + 1}"))
            if nav:
                rows.append(nav)
            if self.changes:
                rows.append([button(t(lang, "subedit.render", n=len(self.changes)), "render")])
        rows.append([button(t(lang, "btn.cancel"), "cancel")])
        return "\n\n".join(body), InlineKeyboardMarkup(inline_keyboard=rows)
