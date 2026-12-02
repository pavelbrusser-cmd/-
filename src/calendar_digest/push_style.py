"""Visible category markers inside the encrypted title, never urgency flags.

Pushover strips HTML colors from mobile notification banners. Unicode markers
survive as plain text; the device controls their precise glyph appearance.
"""


def notification_title(category: str, label: str, *, test: bool = False) -> str:
    marker = "🟡" if category == "birthdays" else "🟣" if category == "optimization" else "🔵"
    return f"{marker} " + ("[Проверка] " if test else "") + label
