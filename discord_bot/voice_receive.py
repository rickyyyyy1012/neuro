"""Hearing people in a voice call: discord-ext-voice-recv -> decrypt -> 16 kHz mono -> sentences -> Whisper.

discord-ext-voice-recv removes Discord's transport encryption but not the end-to-end encryption (DAVE)
below it. Its sink API hands out the raw frames, so the sink here decrypts them itself, with the session that
discord.py keeps for sending. That session is private to discord.py: hence the exact pins in
``requirements.txt`` and the version check in ``problem``.

Only the sink runs in voice_recv's thread. Everything after it runs on the event loop, except Whisper.
"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Awaitable, Callable
import gc
import io
import logging
import time
from typing import Any, NamedTuple
import warnings

from discord_bot.config import DiscordConfig

with warnings.catch_warnings():
    warnings.simplefilter("ignore", DeprecationWarning)  # gone in Python 3.13; the bot's venv is 3.12
    import audioop

log = logging.getLogger("discord_bot.voice_receive")

TESTED_WITH = ("2.7.1", "0.1.7")  # discord.py, davey
RATE_IN, RATE_OUT = 48_000, 16_000
BYTES_PER_S = RATE_OUT * 2
SPEECH_RMS = 150  # a 20 ms frame louder than this is speech (16-bit scale; Discord removes most noise)
PREROLL_FRAMES = 10  # 0.2 s kept from before the first loud frame: words start softly
SILENCE_S = 0.6  # this much quiet ends a sentence
MIN_SPEECH_S = 0.3
MAX_SPEECH_S = 15.0
ECHO_TAIL_S = 0.2  # what is heard this long after the bot stopped speaking may still be her
BARGE_RMS = 300  # while the bot speaks a frame must be louder than SPEECH_RMS to count: it may be her echo
BARGE_IN_S = 0.4  # this much of it interrupts her; less is a cough, and is dropped
TICK_S = 0.1
MAX_WAITING = 4  # sentences waiting for Whisper
FINISH_S = 30.0  # after a call: how long what was said in it may still take
MAX_FILE_S = 300  # only the start of a longer file is transcribed: 10 MB of Opus can be hours

Transcribe = Callable[[bytes], str]
OnSpeech = Callable[[int, str, str], Awaitable[None]]  # user id, display name, text


class SpokenTurn(NamedTuple):
    """When (``time.monotonic``) a sentence was over, ``SILENCE_S`` after its last word, and when its text was there."""

    ended: float
    heard: float


class Segmenter:
    """Cuts one person's audio into sentences by loudness. PCM is 16 kHz mono 16-bit."""

    def __init__(self) -> None:
        self._preroll: deque[bytes] = deque(maxlen=PREROLL_FRAMES)
        self._audio = bytearray()
        self._speech_s = 0.0  # first to last loud frame
        self._quiet_s = 0.0
        self.active = False

    def feed(self, pcm: bytes, gap_s: float = 0.0) -> bytes | None:
        """Add a frame that follows ``gap_s`` seconds of nothing. Returns a sentence if one is complete."""
        done = None
        if self.active and gap_s > 0:
            self._audio += bytes(2 * int(min(gap_s, SILENCE_S) * RATE_OUT))
            self._quiet_s += gap_s
            if self._quiet_s >= SILENCE_S:
                done = self.finish()
        seconds = len(pcm) / BYTES_PER_S
        loud = audioop.rms(pcm, 2) > SPEECH_RMS
        if not self.active:
            if not loud:
                self._preroll.append(pcm)
                return done
            self.active = True
            self._audio += b"".join(self._preroll)
            self._preroll.clear()
        self._audio += pcm
        if loud:
            self._speech_s += self._quiet_s + seconds
            self._quiet_s = 0.0
        else:
            self._quiet_s += seconds
        if self._quiet_s >= SILENCE_S or len(self._audio) >= MAX_SPEECH_S * BYTES_PER_S:
            return self.finish()
        return done

    def finish(self) -> bytes | None:
        """End the sentence now. None if there was none, or only a click."""
        audio, long_enough = bytes(self._audio), self._speech_s >= MIN_SPEECH_S
        self._audio.clear()
        self._speech_s = self._quiet_s = 0.0
        self.active = False
        return audio if long_enough else None


class FrameDecoder:
    """One person's raw frames -> 16 kHz mono PCM. Used from voice_recv's thread."""

    def __init__(self, opus_decoder: Any) -> None:
        self._opus = opus_decoder
        self._resample_state: Any = None
        self._last_timestamp: int | None = None

    def decode(self, opus: bytes | None, timestamp: int) -> tuple[bytes, float]:
        """The audio, and how many seconds were not sent before it. ``opus`` None = a lost packet."""
        mono = audioop.tomono(self._opus.decode(opus, fec=False), 2, 0.5, 0.5)
        gap = 0
        if self._last_timestamp is not None:
            # RTP timestamps count 48 kHz samples and wrap at 32 bits.
            gap = (timestamp - self._last_timestamp) % 2**32 - len(mono) // 2
        self._last_timestamp = timestamp
        pcm, self._resample_state = audioop.ratecv(mono, 2, 1, RATE_IN, RATE_OUT, self._resample_state)
        return pcm, gap / RATE_IN if 0 < gap < 2**31 else 0.0


def decrypt(voice_client: Any, user_id: int, frame: bytes) -> bytes | None:
    """The Opus frame inside an end-to-end encrypted one, or None if it cannot be decrypted."""
    import davey

    state = voice_client._connection  # noqa: SLF001
    if not state.dave_protocol_version or state.dave_session is None:
        return frame  # this call is not end-to-end encrypted
    try:
        return bytes(state.dave_session.decrypt(user_id, davey.MediaType.audio, frame))
    except (KeyboardInterrupt, SystemExit):
        raise
    except BaseException as exc:  # noqa: BLE001 - a panic in davey (Rust) is not an Exception
        if "UnencryptedWhenPassthroughDisabled" in str(exc):
            return frame  # e.g. the silence frames that end a sentence
        log.debug("could not decrypt a frame (%s)", exc)
        return None


def decode_audio(data: bytes) -> Any:
    """An audio file as the 16 kHz mono float array Whisper takes. PyAV brings its own FFmpeg libraries.

    Stops after ``MAX_FILE_S``. faster-whisper 1.2.1 has the same function, but it passes ``av.open`` an argument that
    PyAV 19 no longer has.
    """
    import av
    import numpy as np

    resampler = av.AudioResampler(format="s16", layout="mono", rate=RATE_OUT)
    pieces: list[Any] = [np.empty(0, dtype=np.int16)]
    samples, most = 0, MAX_FILE_S * RATE_OUT
    with av.open(io.BytesIO(data)) as container:
        try:
            for frame in container.decode(audio=0):
                frame.pts = None  # some files have wrong timestamps
                new = [out.to_ndarray().reshape(-1) for out in resampler.resample(frame)]
                pieces += new
                samples += sum(map(len, new))
                if samples >= most:
                    log.info("an audio file is longer than %d s: the rest is left out", MAX_FILE_S)
                    break
        except av.error.InvalidDataError as exc:
            log.debug("the rest of an audio file is broken (%s)", type(exc).__name__)
        pieces += [out.to_ndarray().reshape(-1) for out in resampler.resample(None)]
    return np.concatenate(pieces)[:most].astype(np.float32) / 32768


class Whisper:
    """faster-whisper on the CPU. ``load`` and calls are blocking: use a thread. ``unload`` is not."""

    def __init__(self, model_name: str) -> None:
        self.model_name = model_name
        self.options: dict[str, Any] = {"device": "cpu", "compute_type": "int8"}
        self._model: Any = None
        self._unloads = 0

    @property
    def loaded(self) -> Any | None:
        """The model, if it is in memory. Whoever holds on to it can go on using it after ``unload``."""
        return self._model

    def load(self) -> Any:
        model = self._model
        if model is None:
            from faster_whisper import WhisperModel

            unloads = self._unloads
            try:  # otherwise it asks huggingface.co each time, although the model is on the disk
                model = WhisperModel(self.model_name, local_files_only=True, **self.options)
            except Exception as exc:  # noqa: BLE001 - not there, or only a part of it
                log.info("downloading the Whisper model %s (%s)", self.model_name, type(exc).__name__)
                model = WhisperModel(self.model_name, **self.options)
            if unloads == self._unloads:  # else the bot left the call in the meantime: do not keep it
                self._model = model
        return model

    def unload(self) -> None:
        self._unloads += 1
        if self._model is not None:
            self._model = None
            gc.collect()

    def __call__(self, pcm: bytes) -> str:
        import numpy as np

        model = self.load()  # already done, unless loading failed when the bot joined
        audio = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768
        segments, _info = model.transcribe(audio, language="en", condition_on_previous_text=False)
        return " ".join(s.text.strip() for s in segments).strip()

    def transcribe_file(self, data: bytes, *, model: Any = None, stopped: Callable[[], bool] = lambda: False) -> str:
        """The text of a whole audio file, "" if nobody speaks in it.

        ``model`` is one that is already loaded elsewhere. ``stopped`` is asked between two pieces of the text: the
        process cannot end before this returns.
        """
        segments, _info = (model or self.load()).transcribe(
            decode_audio(data), language="en", condition_on_previous_text=False,
            vad_filter=True,  # without it Whisper makes up words for silence
        )
        texts: list[str] = []
        for segment in segments:  # each one is transcribed when it is asked for
            if stopped():
                break
            texts.append(segment.text.strip())
        return " ".join(texts).strip()


class VoiceReceiver:
    """Listens in the bot's call and reports what people say who may talk to Neuro.

    The Whisper model is in memory only while the bot is in a call and listening, and until what was said there is transcribed.
    What someone says while the bot is speaking, or ``ECHO_TAIL_S`` after, interrupts her once there are ``BARGE_IN_S`` of loud
    speech, and is then heard from its first word. Less than that is dropped, and so is everything with ``barge_in`` off.
    A sentence that began before she spoke is always heard.
    """

    def __init__(
        self,
        config: DiscordConfig,
        on_speech: OnSpeech,
        *,
        transcribe: Transcribe | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.config = config
        self.on_speech = on_speech
        self.whisper = Whisper(config.whisper_model) if transcribe is None else None
        self.transcribe = transcribe or self.whisper
        self.clock = clock
        self._client: Any | None = None
        self._people: dict[int, tuple[str, Segmenter]] = {}
        self._last_frame: dict[int, float] = {}
        self._over_bot: dict[int, float] = {}  # who began to talk while the bot spoke -> seconds of loud speech so far
        self._began_over_bot: set[int] = set()  # whose sentence began while she spoke; one that began before is never dropped
        self._deaf_until = 0.0
        self._sentences: asyncio.Queue[tuple[int, str, bytes, float]] = asyncio.Queue(MAX_WAITING)
        self._ticker: asyncio.Task[None] | None = None
        self._worker: asyncio.Task[None] | None = None  # transcribes what is in ``_sentences``
        self._transcribing: set[asyncio.Task[None]] = set()  # the workers that are at a sentence now
        self._finishing: set[asyncio.Task[None]] = set()  # wait for the workers of calls that have ended
        self._turn: SpokenTurn | None = None  # the last sentence that became a turn, until its answer is heard

    def take_turn(self) -> SpokenTurn | None:
        """The times of the last sentence passed to ``on_speech``, once."""
        turn, self._turn = self._turn, None
        return turn

    # ------------------------------------------------------ joining, leaving

    def problem(self) -> str | None:
        """Why the bot will not listen, or None if it will."""
        if self.config.listen_mode == "off":
            return self.config.listen_off_reason
        try:
            import davey
            import discord
            from discord.ext import voice_recv  # noqa: F401
        except ImportError as exc:
            return f"{exc.name} is not installed, see discord_bot/requirements.txt"
        found = (discord.__version__, davey.__version__)
        if found != TESTED_WITH:
            return f"it needs discord.py {TESTED_WITH[0]} and davey {TESTED_WITH[1]}, not {found[0]} and {found[1]}"
        return None

    def connect_options(self) -> dict[str, Any]:
        """Arguments for ``channel.connect``. A bot that does not listen joins deafened, and says so to everyone."""
        problem = self.problem()
        if problem is not None:
            log.warning("not listening in calls: %s", problem)
            return {"self_deaf": True}
        from discord.ext import voice_recv

        return {"self_deaf": False, "cls": voice_recv.VoiceRecvClient}

    def start(self, voice_client: Any) -> None:
        """Listen on a client that was connected with ``connect_options``. Does nothing if that said deafened.

        What was said in an earlier call may still be transcribed: this one's sentences come after it.
        """
        self.stop()
        if not hasattr(voice_client, "listen"):
            return
        self._client = voice_client
        loop = asyncio.get_running_loop()

        def stopped(error: Exception | None) -> None:  # called in one of voice_recv's threads
            if error is not None:
                log.error("stopped listening (%s): use /leave and /join", type(error).__name__)

        voice_client.listen(make_sink(self.config, lambda *frame: loop.call_soon_threadsafe(self.hear, *frame)),
                            after=stopped)
        self._ticker = asyncio.create_task(self._tick_loop())
        self._worker = asyncio.create_task(self._transcribe_loop(self._sentences, tuple(self._finishing)))
        log.info("listening in the call (%s)", self.config.listen_mode)

    def stop(self) -> None:
        """Stop listening now. Every sentence that was complete by then is still transcribed and passed on, and then Whisper is freed."""
        if self._ticker is not None:
            self._ticker.cancel()
        client, self._client, self._ticker = self._client, None, None
        self._people.clear()
        self._last_frame.clear()
        self._over_bot.clear()
        self._began_over_bot.clear()
        self._turn = None
        if client is not None and client.is_listening():
            client.stop_listening()
        worker, self._worker = self._worker, None
        if worker is not None and worker not in self._transcribing and self._sentences.empty():
            worker.cancel()
        elif worker is not None:
            finishing = asyncio.create_task(self._finish(self._sentences))
            self._finishing.add(finishing)
            finishing.add_done_callback(lambda task: self._finished(task, worker))
        self._sentences = asyncio.Queue(MAX_WAITING)
        self._unload_if_unused()

    @staticmethod
    async def _finish(sentences: asyncio.Queue[Any]) -> None:
        try:
            async with asyncio.timeout(FINISH_S):
                await sentences.join()
        except TimeoutError:
            log.warning("what was said last in a call took too long to transcribe: it is dropped")

    def _finished(self, task: asyncio.Task[None], worker: asyncio.Task[None]) -> None:
        """Also if it was given up. A thread in which Whisper hangs cannot be stopped, but nobody listens to it any more."""
        worker.cancel()
        self._finishing.discard(task)
        self._unload_if_unused()

    def _unload_if_unused(self) -> None:
        """Not while the bot listens in another call by now, or still transcribes."""
        if self.whisper is not None and self._client is None and not self._finishing:
            self.whisper.unload()

    async def finish(self, within_s: float) -> None:
        """The bot closes: wait this long for what was said last, and drop the rest."""
        if self._finishing:
            _, late = await asyncio.wait(self._finishing, timeout=within_s)
            for task in late:
                task.cancel()
            await asyncio.gather(*late, return_exceptions=True)

    # -------------------------------------------------------------- hearing

    def _bot_is_speaking(self) -> bool:
        now = self.clock()
        if self._client is not None and self._client.is_playing():
            self._deaf_until = now + ECHO_TAIL_S
        return now < self._deaf_until

    def hear(self, user_id: int, name: str, pcm: bytes, gap_s: float = 0.0) -> None:
        """One 20 ms frame from the call."""
        if self._client is None:
            return
        speaking = self._bot_is_speaking()
        if speaking and not self.config.barge_in:
            return
        _, segmenter = self._people.get(user_id) or (name, Segmenter())
        self._people[user_id] = (name, segmenter)
        self._last_frame[user_id] = self.clock()
        was_active = segmenter.active
        sentence = segmenter.feed(pcm, gap_s)
        if was_active and (sentence is not None or not segmenter.active or gap_s >= SILENCE_S):
            self._ended(user_id, sentence)
            was_active = False
        if speaking and segmenter.active:
            if not was_active:
                self._began_over_bot.add(user_id)
            self._over_bot.setdefault(user_id, 0.0)
        if user_id in self._over_bot and audioop.rms(pcm, 2) > BARGE_RMS:
            self._over_bot[user_id] += len(pcm) / BYTES_PER_S
            if speaking and self._over_bot[user_id] >= BARGE_IN_S:
                self._interrupt()

    def _interrupt(self) -> None:
        log.info("interrupted while speaking")
        self._client.stop_playing()  # not stop(): that would end the listening too
        self._deaf_until = 0.0

    def tick(self) -> None:
        """Discord sends nothing while someone is silent, so a sentence can also end without another frame."""
        self._bot_is_speaking()  # keeps the echo tail right when nobody else makes a sound
        now = self.clock()
        for user_id, (_, segmenter) in self._people.items():
            if segmenter.active and now - self._last_frame[user_id] >= SILENCE_S:
                self._ended(user_id, segmenter.finish())

    def _ended(self, user_id: int, sentence: bytes | None) -> None:
        """Someone stopped talking. ``sentence`` is None if it was only a click."""
        loud_s = self._over_bot.pop(user_id, BARGE_IN_S)
        may_be_echo = user_id in self._began_over_bot
        self._began_over_bot.discard(user_id)
        if sentence is None or (may_be_echo and loud_s < BARGE_IN_S):
            return
        try:
            self._sentences.put_nowait((user_id, self._people[user_id][0], sentence, time.monotonic()))
        except asyncio.QueueFull:
            log.warning("dropped a sentence: too many are waiting to be transcribed")

    async def _tick_loop(self) -> None:
        while True:
            await asyncio.sleep(TICK_S)
            self.tick()

    async def _transcribe_loop(self, sentences: asyncio.Queue[tuple[int, str, bytes, float]], before: tuple[asyncio.Task[None], ...]) -> None:
        """``before`` is what is still finishing from earlier calls."""
        if self.whisper is not None:
            try:
                await asyncio.to_thread(self.whisper.load)
            except Exception as exc:  # noqa: BLE001 - e.g. the download failed; the first sentence tries again
                log.error("could not load the Whisper model (%s)", type(exc).__name__)
        if before:
            await asyncio.wait(before)
        this: Any = asyncio.current_task()
        while True:
            user_id, name, pcm, ended = await sentences.get()
            self._transcribing.add(this)
            try:
                text = await asyncio.to_thread(self.transcribe, pcm)
                if text and self.config.accepts_speech(user_id, text):
                    self._turn = SpokenTurn(ended, time.monotonic())
                    await self.on_speech(user_id, name, text)
                else:
                    log.debug("ignored %.1f s of speech", len(pcm) / BYTES_PER_S)  # never what was said
            except Exception as exc:  # noqa: BLE001 - one bad sentence must not end the listening
                log.error("could not handle speech from the call (%s)", type(exc).__name__)
            finally:
                self._transcribing.discard(this)
                sentences.task_done()


def make_sink(config: DiscordConfig, deliver: Callable[[int, str, bytes, float], Any]) -> Any:
    """The voice_recv sink. Built here because voice_recv is only installed in the bot's own environment."""
    from discord.ext import voice_recv
    from discord.opus import Decoder

    class Sink(voice_recv.AudioSink):
        """``write`` runs in voice_recv's thread and must never raise: that would end the listening."""

        def __init__(self) -> None:
            super().__init__()
            self._decoders: dict[int, FrameDecoder] = {}  # by SSRC: one stream of one person

        def wants_opus(self) -> bool:
            return True  # voice_recv must not decode: it would feed ciphertext to Opus

        def cleanup(self) -> None: ...

        def write(self, user: Any, data: Any) -> None:
            try:
                self._write(user, data.packet)
            except Exception as exc:  # noqa: BLE001 - mostly "corrupted stream" for the odd frame
                log.debug("dropped a frame (%s)", exc)

        def _write(self, user: Any, packet: Any) -> None:
            client = self.voice_client
            user_id = user.id if user is not None else client._get_id_from_ssrc(packet.ssrc)  # noqa: SLF001
            if user_id is None or getattr(user, "bot", False) or not config.hears(user_id):
                return  # whoever may not talk to Neuro is not even decoded
            opus = None
            if packet:  # false for a packet that got lost: Opus fills that in
                opus = decrypt(client, user_id, bytes(packet.decrypted_data or b""))
                if opus is None:
                    return
            decoder = self._decoders.get(packet.ssrc)
            if decoder is None:
                decoder = self._decoders[packet.ssrc] = FrameDecoder(Decoder())
            name = user.display_name if user is not None else "someone"
            deliver(user_id, name, *decoder.decode(opus, packet.timestamp))

    return Sink()
