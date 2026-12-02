import audioop
from time import monotonic
from unicodedata import normalize


# A standalone counterquestion inherits the addressee of the previous exchange.
COUNTERQUESTIONS = (
    "你呢", "那你呢", "你觉得呢", "那你觉得呢", "你怎么看", "你怎么想",
    "andyou", "whataboutyou", "howaboutyou", "whatdoyouthink",
    "そっちは", "そちらは", "あなたは", "君は", "きみは", "どう思う", "どう思いますか",
)
LONGER_THAN_QUESTION = max(len(phrase) for phrase in COUNTERQUESTIONS) + 1


class RoomTurn:
    """Follow Live's input/output transcript timeline for short ambiguous questions."""

    def __init__(self):
        self.input_end = None
        self.reply_end = -1
        self.words = ""
        self.players_were_talking = True
        self.quiet = False
        self.last_dropped_sound = float("-inf")

    def hear(self, event):
        start, end = event.get("start_ms"), event.get("end_ms")
        if start is None or end is None or (self.input_end is not None and end < self.input_end):
            return False
        fragment = "".join(c for c in normalize("NFKC", event["delta"]).casefold() if c.isalnum())
        if not fragment:
            return False
        if (self.input_end is None or start - self.input_end >= 900
                or self.input_end < self.reply_end <= start):
            self.players_were_talking = self.reply_end < 0 or (
                self.input_end is not None and self.input_end > self.reply_end)
            self.words = ""
        self.input_end = end
        # Once a phrase is longer than every counterquestion it stays substantive
        # until the next utterance, without accumulating the full room transcript.
        self.words = (self.words + fragment)[:LONGER_THAN_QUESTION]
        was_quiet = self.quiet
        self.quiet = self.players_were_talking and self.words in COUNTERQUESTIONS
        return self.quiet and not was_quiet

    def spoke(self, event):
        if "end_ms" in event:
            self.reply_end = max(self.reply_end, event["end_ms"])

    def holding(self):
        return self.quiet or monotonic() - self.last_dropped_sound < .32

    def discard(self, pcm):
        if not self.holding():
            return False
        if audioop.rms(pcm, 2) > 100:
            self.last_dropped_sound = monotonic()
        return True
