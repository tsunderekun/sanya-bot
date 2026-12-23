from dataclasses import dataclass

DEFAULT_LEVEL = 1
TONE_LABELS = ("дружелюбно", "как раньше", "поострее", "жёсткий стёб")
LORE_LABELS = ("только по запросу", "к месту", "активно", "максимум по теме")
STICKER_LABELS = ("выкл", "10%", "25%", "50%")


@dataclass(frozen=True)
class ReplyStyle:
    tone: int = DEFAULT_LEVEL
    lore: int = DEFAULT_LEVEL

    def __post_init__(self):
        if type(self.tone) is not int or self.tone not in range(len(TONE_LABELS)):
            raise ValueError("Invalid tone level")
        if type(self.lore) is not int or self.lore not in range(len(LORE_LABELS)):
            raise ValueError("Invalid lore level")


@dataclass(frozen=True)
class ChatReplySettings:
    mode: str = "normal"
    style: ReplyStyle = ReplyStyle()
    sticker_level: int | None = None
    voice_chance: int = 0
