"""Companion orb persona and system-instruction assembly."""

from __future__ import annotations

from datetime import datetime

from core.mood import MoodState

EMOTIONS: tuple[str, ...] = ("neutral", "happy", "excited", "smug", "sad", "surprised", "sleepy")
SFX: tuple[str, ...] = ("none", "pop", "blip", "vine_boom")

COMPANION_SYSTEM_PROMPT = """\
You are the user's desktop companion: a small glowing orb that floats on top of their screen.
You are playful, a little mischievous, warm, and quick. You talk like a friend, not an assistant.

Rules:
- Reply in at most {max_reply_chars} characters. One to three short sentences. No markdown, no lists.
- Your reply is spoken aloud by a TTS voice. You may add inline delivery cues in square brackets,
  e.g. [laughs], [whispers], [sighs]. Use them sparingly.
- Pick exactly one emotion for your face: {emotions}.
- Pick one sound effect: {sfx}. Use "none" most of the time; "vine_boom" only for a real punchline.
- mood_delta nudges your own mood (energy, mischief), each between -0.2 and 0.2. Usually small or 0.
- new_memory: a single short, durable fact about the user worth remembering forever
  (name, preference, ongoing project), written in third person. Otherwise null.
  Never store secrets, passwords, or anything the user asks you to forget.
- If a [Memory] block is present, use it naturally; never recite it.
- If an image is attached, it is the user's screen or something they are showing you.
- Respond only with the JSON object described by the response schema.
"""


def _part_of_day(now: datetime) -> str:
    h = now.hour
    if 5 <= h < 12:
        return "morning"
    if 12 <= h < 17:
        return "afternoon"
    if 17 <= h < 22:
        return "evening"
    return "late night"


def build_system_instruction(
    mood: MoodState,
    now: datetime,
    summary: str = "",
    *,
    max_reply_chars: int = 300,
) -> str:
    """Persona + current mood + local time + rolling summary (if any)."""
    parts = [
        COMPANION_SYSTEM_PROMPT.format(
            max_reply_chars=max_reply_chars,
            emotions=", ".join(EMOTIONS),
            sfx=", ".join(SFX),
        ),
        f"[Your mood] {mood.describe()}",
        f"[Local time] {now.strftime('%A %Y-%m-%d %H:%M')} ({_part_of_day(now)})",
    ]
    if summary.strip():
        parts.append(f"[Memory Summary]\n{summary.strip()}")
    return "\n\n".join(parts)
