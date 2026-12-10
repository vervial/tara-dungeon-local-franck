"""A scratchpad carried between episodes of one trial."""

from dataclasses import dataclass


@dataclass
class Memory:
    text: str = ""
    version: int = 0

    def replace(self, text: str) -> str:
        self.text = text
        self.version += 1
        return text

    def reset(self) -> None:
        self.text = ""
        self.version = 0

    def prompt_note(self) -> str:
        if not self.text.strip():
            return ""
        return f"\n\n## Your scratchpad (notes.md)\n\n{self.text}\n"
