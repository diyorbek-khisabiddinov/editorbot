"""Tests for the sound, caption-fit and crash-safety upgrades."""

from __future__ import annotations

import asyncio
import dataclasses
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import editor
from ai_router import AiRouter
from config import load_settings
from db import JobDatabase
from editor import (
    CAPTION_LEAD_SEC,
    Piece,
    VideoEditor,
    VideoProbe,
    Word,
    audio_post_chain,
    build_audio_measure_graph,
    build_cues,
    build_filtergraph,
    denoise_filter,
    parse_loudnorm_stats,
    write_ass_subtitles,
)
from styles import CAPTION_STYLES, EditOptions
from textfit import fit_font_size, text_width_px

HAS_FFMPEG = shutil.which("ffmpeg") is not None

LOUDNORM_STDERR = """
[Parsed_loudnorm_3 @ 0x55]
{
	"input_i" : "-23.41",
	"input_tp" : "-6.02",
	"input_lra" : "5.10",
	"input_thresh" : "-33.66",
	"output_i" : "-14.20",
	"output_tp" : "-1.50",
	"output_lra" : "4.00",
	"output_thresh" : "-24.40",
	"normalization_type" : "dynamic",
	"target_offset" : "0.20"
}
"""


class SoundTests(unittest.TestCase):
    def test_fft_denoise_fallback_follows_noise_floor(self) -> None:
        self.assertIsNone(denoise_filter(-75.0, None))  # clean mic: leave the voice alone
        self.assertEqual(denoise_filter(None, None), "afftdn=nf=-36:nr=16")  # unknown floor
        quiet_room = denoise_filter(-58.0, None)
        noisy_room = denoise_filter(-40.0, None)
        self.assertEqual(quiet_room, "afftdn=nf=-46:nr=12")  # its scale sits ~12 dB over our floor
        self.assertEqual(noisy_room, "afftdn=nf=-28:nr=20")
        self.assertNotIn("tn=", noisy_room or "")  # noise tracking leaves the noise in on FFmpeg 5+
        self.assertIn("nf=-20", denoise_filter(-5.0, None) or "")  # clamped to afftdn's range

    def test_voice_model_denoise(self) -> None:
        self.assertTrue(editor.DENOISE_MODEL_PATH.is_file(), "bundled RNNoise model missing")
        self.assertIsNone(denoise_filter(-75.0))  # clean mic: still untouched
        quiet, mid, loud = denoise_filter(-55.0), denoise_filter(-45.0), denoise_filter(-30.0)
        for f in (quiet, mid, loud):
            self.assertIn("aresample=48000,arnndn=m='", f or "")
        self.assertIn("mix=0.9", quiet or "")
        self.assertIn("mix=0.95", mid or "")
        self.assertIn("mix=1", loud or "")
        self.assertIn("C\\:/x/m.rnnn", denoise_filter(-40.0, "C:\\x\\m.rnnn") or "")

    def test_chain_levels_speech_and_uses_measured_loudness(self) -> None:
        stats = parse_loudnorm_stats(LOUDNORM_STDERR)
        assert stats is not None
        self.assertAlmostEqual(stats["input_i"], -23.41)
        chain = audio_post_chain(EditOptions(audio_mode="studio"), noise_floor_db=-50.0, loudness=stats)
        self.assertIn("dynaudnorm", chain)
        self.assertIn("deesser", chain)
        self.assertIn("equalizer=f=3300", chain)  # voice presence EQ
        # measured -23.41 LUFS -> one fixed +9.41 dB gain and a true-peak limiter (no pumping)
        self.assertIn("volume=9.41dB,aresample=192000,alimiter=limit=0.794", chain)
        self.assertTrue(chain.startswith("afade=t=in:d=0.03,"))
        self.assertNotIn("loudnorm", chain)
        self.assertTrue(chain.endswith("aresample=48000"))
        self.assertEqual(audio_post_chain(EditOptions(audio_mode="original"), loudness=stats), "")

    def test_final_stage_falls_back_and_caps_gain(self) -> None:
        stats = parse_loudnorm_stats(LOUDNORM_STDERR)
        assert stats is not None
        try:
            # FFmpeg without alimiter: the measured, linear loudnorm as before
            editor.set_unusable_filters({"alimiter", "voice_eq"})
            chain = audio_post_chain(EditOptions(audio_mode="studio"), noise_floor_db=-50.0, loudness=stats)
            self.assertIn("measured_I=-23.41", chain)
            self.assertIn("linear=true", chain)
            self.assertNotIn("equalizer", chain)
        finally:
            editor.set_unusable_filters(set())
        # a near-silent recording is not blasted up by more than MAX_GAIN_DB
        quiet = dict(stats, input_i=-60.0)
        chain = audio_post_chain(EditOptions(audio_mode="studio"), noise_floor_db=-50.0, loudness=quiet)
        self.assertIn(f"volume={editor.MAX_GAIN_DB:.2f}dB", chain)
        # an already loud one is turned down, never clipped
        loud = dict(stats, input_i=-8.0)
        self.assertIn("volume=-6.00dB", audio_post_chain(EditOptions(audio_mode="studio"), noise_floor_db=-50.0, loudness=loud))

    @unittest.skipUnless(HAS_FFMPEG, "ffmpeg not installed")
    def test_loud_voice_never_clips(self) -> None:
        """Real FFmpeg: a loud voice with sharp peaks comes out at about -14 LUFS with true peaks
        under -1 dBFS after AAC encoding."""
        editor.probe_audio_filters("ffmpeg")
        if not editor.filter_usable("alimiter"):
            self.skipTest("this FFmpeg has no alimiter")
        with tempfile.TemporaryDirectory() as tmp:
            src, out = Path(tmp) / "in.wav", Path(tmp) / "out.m4a"
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                            ("aevalsrc='0.3*(sin(2*PI*150*t)+0.6*sin(2*PI*300*t+1)+0.3*sin(2*PI*2900*t))"
                             "*(0.5+0.5*sin(2*PI*3*t))*between(mod(t\\,2.3)\\,0\\,1.7)':s=48000:d=8"),
                            str(src)], check=True)
            m = audio_post_chain(EditOptions(audio_mode="studio"), noise_floor_db=-60.0, measure=True)
            r = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(src), "-af", m, "-f", "null", "-"],
                               capture_output=True, text=True, check=True)
            stats = parse_loudnorm_stats(r.stderr)
            assert stats is not None
            chain = audio_post_chain(EditOptions(audio_mode="studio"), noise_floor_db=-60.0, loudness=stats)
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-af", chain,
                            "-c:a", "aac", "-b:a", "160k", str(out)], check=True)
            r = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(out), "-af", "ebur128=peak=true",
                                "-f", "null", "-"], capture_output=True, text=True, check=True)
            summary = r.stderr[r.stderr.rfind("Summary"):]
            lufs = float(summary.split("I:")[1].split("LUFS")[0])
            peak = float(summary.split("Peak:")[1].split("dBFS")[0])
            self.assertLess(abs(lufs - editor.LOUDNESS_I), 2.0)
            self.assertLess(peak, -1.0)

    def test_expander_quiets_pauses_only_with_measured_loudness(self) -> None:
        stats = parse_loudnorm_stats(LOUDNORM_STDERR)
        chain = audio_post_chain(EditOptions(audio_mode="studio"), noise_floor_db=-50.0, loudness=stats)
        if editor.filter_usable("agate"):
            self.assertIn("agate=", chain)
            # the gate sits 16 dB under the measured voice and runs before the final gain
            self.assertLess(chain.index("agate="), chain.index("volume=") if "volume=" in chain else len(chain))
        self.assertNotIn("agate=", audio_post_chain(EditOptions(audio_mode="studio"), noise_floor_db=-50.0, measure=True))
        self.assertNotIn("agate=", audio_post_chain(EditOptions(audio_mode="studio"), noise_floor_db=-50.0, loudness=stats, level="basic"))
        try:
            editor.set_unusable_filters({"agate"})
            self.assertNotIn("agate=", audio_post_chain(EditOptions(audio_mode="studio"), noise_floor_db=-50.0, loudness=stats))
        finally:
            editor.set_unusable_filters(set())

    @unittest.skipUnless(HAS_FFMPEG, "ffmpeg not installed")
    def test_noisy_voice_comes_out_clean_and_unclipped(self) -> None:
        """Real FFmpeg, full two-pass chain + AAC: a quiet voice over hiss and hum must come out with
        much less noise between words, no clipped samples and true peaks under -1 dBFS."""
        import numpy as np

        editor.probe_audio_filters("ffmpeg")
        voice = ("0.08*(sin(2*PI*180*t)+0.5*sin(2*PI*360*t+1)+0.3*sin(2*PI*1200*t)+0.2*sin(2*PI*2900*t))"
                 "*(0.6+0.4*sin(2*PI*4*t))*between(mod(t\\,2.5)\\,0\\,1.6)")
        with tempfile.TemporaryDirectory() as tmp:
            src, out, pcm = Path(tmp) / "in.wav", Path(tmp) / "out.m4a", Path(tmp) / "out.wav"
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"aevalsrc='{voice}':s=48000:d=10",
                            "-f", "lavfi", "-i", "anoisesrc=c=pink:a=0.01:d=10:r=48000:seed=7",
                            "-f", "lavfi", "-i", "sine=f=50:r=48000:d=10",
                            "-filter_complex", "[2]volume=0.004[h];[0][1][h]amix=inputs=3:normalize=0",
                            "-ac", "1", str(src)], check=True)
            m = audio_post_chain(EditOptions(audio_mode="studio"), noise_floor_db=-50.0, measure=True)
            r = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(src), "-af", m, "-f", "null", "-"],
                               capture_output=True, text=True, check=True)
            stats = parse_loudnorm_stats(r.stderr)
            assert stats is not None
            chain = audio_post_chain(EditOptions(audio_mode="studio"), noise_floor_db=-50.0, loudness=stats)
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-af", chain,
                            "-c:a", "aac", "-b:a", "160k", str(out)], check=True)
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(out), "-af", "pan=mono|c0=c0",
                            "-c:a", "pcm_f32le", str(pcm)], check=True)

            def snr(path: Path) -> tuple[float, float]:
                raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-af", "pan=mono|c0=c0",
                                      "-f", "f32le", "-ar", "48000", "-"], capture_output=True, check=True).stdout
                x = np.frombuffer(raw, np.float32)
                t = np.arange(len(x)) / 48000.0
                phase = np.mod(t, 2.5)
                talk, gap = (phase > 0.3) & (phase < 1.3), (phase > 1.9) & (phase < 2.4)
                db = lambda v: 10 * np.log10(np.mean(v ** 2) + 1e-12)
                return db(x[talk]) - db(x[gap]), float(np.max(np.abs(x)))

            snr_in, _ = snr(src)
            snr_out, peak = snr(pcm)
            r = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(out), "-af", "ebur128=peak=true",
                                "-f", "null", "-"], capture_output=True, text=True, check=True)
            summary = r.stderr[r.stderr.rfind("Summary"):]
            true_peak = float(summary.split("Peak:")[1].split("dBFS")[0])
        self.assertGreater(snr_out, snr_in + 8)  # pauses at least 8 dB quieter relative to the voice
        self.assertLess(peak, 0.99)  # no clipped samples
        self.assertLess(true_peak, -1.0)

    def test_loudnorm_parse_rejects_silence_and_junk(self) -> None:
        self.assertIsNone(parse_loudnorm_stats("no json here"))
        self.assertIsNone(parse_loudnorm_stats(LOUDNORM_STDERR.replace('"-23.41"', '"-inf"')))
        self.assertIsNone(parse_loudnorm_stats(LOUDNORM_STDERR.replace('"-23.41"', '"-80.0"')))

    def test_measure_graph_is_audio_only_with_the_same_cuts(self) -> None:
        pieces = [Piece(0.0, 2.0, fade_out=True), Piece(3.0, 5.0, fade_in=True)]
        g = build_audio_measure_graph(pieces, EditOptions(audio_mode="studio"), -45.0)
        self.assertNotIn("[0:v]", g)
        self.assertIn("concat=n=2:v=0:a=1", g)
        self.assertIn("print_format=json", g)
        self.assertIn("afade=t=in", g)
        full, _v, _a = build_filtergraph(
            probe=VideoProbe(5.0, 1080, 1920, True, 30.0), pieces=pieces, options=EditOptions(audio_mode="studio"),
            ass_name=None, fonts_dir=None, noise_floor_db=-45.0,
        )
        self.assertIn("atrim=start=3.000000000:end=5.000000000", full)
        self.assertIn("arnndn=m=", full)


def _has_flite() -> bool:
    if not HAS_FFMPEG:
        return False
    out = subprocess.run(["ffmpeg", "-hide_banner", "-filters"], capture_output=True, text=True).stdout
    return " flite " in out


HAS_FLITE = _has_flite()


@unittest.skipUnless(HAS_FFMPEG and (HAS_FLITE or shutil.which("say")), "requires FFmpeg and flite or say")
class VoiceDenoiseRenderTests(unittest.TestCase):
    def test_room_noise_is_removed_between_words(self) -> None:
        """Synthetic speech over pink noise: the denoiser must take most of the noise out of the
        pauses while the speech level stays the same."""
        import numpy as np
        import wave

        def frames_db(path: Path) -> Any:
            with wave.open(str(path)) as w:
                x = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(float) / 32768
            fr = 960
            n = len(x) // fr
            return np.array([10 * np.log10(np.mean(x[i * fr:(i + 1) * fr] ** 2) + 1e-12) for i in range(n)])

        with tempfile.TemporaryDirectory() as tmp:
            clean, noisy = Path(tmp) / "clean.wav", Path(tmp) / "noisy.wav"
            phrase = "Hello friends. Today I will tell you something important. Thank you."
            voice = ["-f", "lavfi", "-i", f"flite=text='{phrase}'"]
            if not HAS_FLITE:
                # Homebrew FFmpeg lacks flite. Synthesize to a file, never to the speakers.
                recording = Path(tmp) / "voice.aiff"
                subprocess.run(["say", "-v", "Alex", "-o", str(recording), phrase], check=True)
                voice = ["-i", str(recording)]
            subprocess.run(
                ["ffmpeg", "-v", "error", "-y", *voice,
                 "-af", "apad=pad_dur=0.5,aresample=48000", "-ac", "1", str(clean)], check=True)
            subprocess.run(
                ["ffmpeg", "-v", "error", "-y", "-i", str(clean), "-f", "lavfi", "-i",
                 "anoisesrc=c=pink:a=0.03:d=30:r=48000", "-filter_complex",
                 "[0][1]amix=inputs=2:duration=first:normalize=0", "-ac", "1", str(noisy)], check=True)
            ref = frames_db(clean)
            speech = ref > -45
            out = {}
            for name, dn in (("old", "anull"), ("new", denoise_filter(-40.0))):
                dst = Path(tmp) / f"{name}.wav"
                subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(noisy), "-af",
                                f"highpass=f=70,{dn},aresample=48000", "-ac", "1", str(dst)], check=True)
                e = frames_db(dst)[: len(ref)]
                m = speech[: len(e)]
                out[name] = (float(np.median(e[~m])), float(np.median(e[m])))
        (old_gap, old_voice), (new_gap, new_voice) = out["old"], out["new"]
        self.assertLess(new_gap, old_gap - 15)  # at least 15 dB less noise between words
        self.assertGreater(new_voice, old_voice - 1.5)  # speech level kept


class VocabularyTests(unittest.TestCase):
    def test_stt_prompt_carries_the_speakers_terms(self) -> None:
        self.assertEqual(editor.stt_prompt("en"), editor._INITIAL_PROMPTS["en"])
        p = editor.stt_prompt("uz", ("Khissab", "Payme"))
        assert p is not None
        self.assertTrue(p.startswith(editor._INITIAL_PROMPTS["uz"]))
        self.assertIn("Khissab, Payme.", p)
        self.assertEqual(editor.stt_prompt(None, ("Khissab",)), "Khissab.")
        long = editor.stt_prompt(None, tuple(f"term{i:03d}" for i in range(200)))
        assert long is not None
        self.assertLess(len(long), 320)  # stays inside Whisper's prompt window

    def test_subtitle_check_is_told_the_spelling(self) -> None:
        from tests.test_ai_router import chat_ok, make_router
        from ai_tasks import edit_transcript

        router, transport, _ = make_router(lambda c: chat_ok({"lines": ["Khissab zo'r."], "langs": ["uz"]}))
        asyncio.run(edit_transcript(["hisob zor"], language="uz", ai=router, cut=False, fix=True, hook=False,
                                    vocabulary=("Khissab",)))
        user = transport.calls[0]["body"]["messages"][-1]["content"]
        self.assertIn("write it exactly like this: Khissab", str(user))
        router2, transport2, _ = make_router(lambda c: chat_ok({"title": "T", "caption": "C"}))
        asyncio.run(edit_transcript(["a"], language="uz", ai=router2, cut=False, fix=False, hook=True,
                                    vocabulary=("Khissab",)))
        self.assertNotIn("Khissab", str(transport2.calls[0]["body"]))  # only the subtitle fix needs it


class CaptionFitTests(unittest.TestCase):
    def test_width_estimate_matches_libass(self) -> None:
        # Measured with libass 0.17: "O'ZGARTIRILMAGANLIGI" at size 100 is ~817 px wide.
        self.assertAlmostEqual(text_width_px("O'ZGARTIRILMAGANLIGI", 100), 817, delta=25)

    def test_long_word_is_shrunk_short_word_is_not(self) -> None:
        self.assertEqual(fit_font_size(["SALOM"], 104, 960, outline=6), 104)
        size = fit_font_size(["ДОСТОПРИМЕЧАТЕЛЬНОСТИ"], 104, 960, outline=6)
        self.assertLess(size, 104)
        self.assertLessEqual(text_width_px("ДОСТОПРИМЕЧАТЕЛЬНОСТИ", size, 6), 960)

    def test_ass_gets_fs_tag_only_when_needed(self) -> None:
        style = CAPTION_STYLES["word"]
        words = [Word(0.0, 0.5, "salom"), Word(0.6, 1.4, "достопримечательности")]
        cues = build_cues(words, style, 2.0)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "c.ass"
            write_ass_subtitles(cues, style, path)
            lines = [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.startswith("Dialogue")]
        sizes = {}
        for line in lines:
            sizes["salom" if "salom" in line else "long"] = int(re.search(r"\\fs(\d+)", line)[1])
            self.assertTrue("salom" in line or "достопримечательности" in line)
        self.assertEqual(sizes["salom"], round(style.font_size * 1.0))
        self.assertLess(sizes["long"], style.font_size)

    def test_captions_lead_the_voice_without_overlapping(self) -> None:
        words = [Word(1.0, 1.4, "Hello."), Word(1.42, 1.8, "World."), Word(3.0, 3.4, "Again.")]
        cues = build_cues(words, CAPTION_STYLES["karaoke"], 5.0)
        self.assertAlmostEqual(cues[0].start, 1.0 - CAPTION_LEAD_SEC)
        self.assertGreaterEqual(cues[1].start, words[0].end)  # never before the last word is said
        for a, b in zip(cues, cues[1:]):
            self.assertLessEqual(a.end, b.start + 1e-9)


class CrashLoopTests(unittest.TestCase):
    def test_job_that_keeps_crashing_the_bot_is_dropped(self) -> None:
        async def scenario() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                db = JobDatabase(Path(tmp) / "t.db")
                await db.connect()
                job_id, _ = await db.enqueue_job(
                    user_id=5, chat_id=50, file_id="f", file_unique_id=None, file_size_bytes=1,
                    duration_sec=3.0, style="custom", status_message_id=9,
                )
                await db.claim_next_job()  # attempt 1, then the process dies
                self.assertEqual(await db.fail_crash_looping_jobs(), [])
                self.assertEqual(await db.recover_stale_processing_jobs(), 1)
                await db.claim_next_job()  # attempt 2, dies again
                self.assertEqual(await db.fail_crash_looping_jobs(), [(job_id, 5, 50, 9)])
                self.assertEqual(await db.recover_stale_processing_jobs(), 0)
                self.assertIsNone(await db.claim_next_job())
                self.assertEqual((await db.get_stats())["failed"], 1)
                await db.close()

        asyncio.run(scenario())

    def test_clean_shutdown_does_not_count_as_a_crash(self) -> None:
        async def scenario() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                db = JobDatabase(Path(tmp) / "t.db")
                await db.connect()
                await db.enqueue_job(
                    user_id=5, chat_id=5, file_id="f", file_unique_id=None, file_size_bytes=1,
                    duration_sec=3.0, style="custom",
                )
                for _ in range(3):
                    job = await db.claim_next_job()
                    assert job is not None
                    await db.release_job(job.id)
                self.assertEqual(await db.fail_crash_looping_jobs(), [])
                self.assertIsNotNone(await db.claim_next_job())
                await db.close()

        asyncio.run(scenario())


def _make_clip(path: Path, seconds: float = 3.0, crf: int = 28) -> None:
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=s=640x360:r=30:d={seconds}",
         "-f", "lavfi", "-i", f"sine=f=220:d={seconds}", "-c:v", "libx264", "-preset", "ultrafast",
         "-crf", str(crf), "-c:a", "aac", "-shortest", str(path)],
        check=True,
    )


@unittest.skipUnless(HAS_FFMPEG, "ffmpeg not installed")
class RenderSafetyTests(unittest.TestCase):
    def _editor(self, **overrides: object) -> VideoEditor:
        settings = load_settings(env_file=None, require_token=False)
        settings = dataclasses.replace(settings, **overrides)
        return VideoEditor(settings, AiRouter(settings.ai))

    def test_failed_render_is_retried_in_safe_mode(self) -> None:
        real = editor._run_ffmpeg_with_progress
        graphs: list[str] = []

        async def flaky(cmd, **kw):  # type: ignore[no-untyped-def]
            graphs.append(cmd[cmd.index("-filter_complex") + 1])
            if len(graphs) == 1:
                return 1, "Cannot allocate memory"
            return await real(cmd, **kw)

        async def scenario(tmp: Path) -> Path:
            src = tmp / "in.mp4"
            _make_clip(src)
            ed = self._editor()
            probe = await editor.probe_video(src)
            pieces = [Piece(0.0, 1.4, zoom=False, fade_out=True), Piece(1.6, 3.0, zoom=True, fade_in=True)]
            with mock.patch.object(editor, "_run_ffmpeg_with_progress", flaky):
                out, _notes = await ed._render(
                    job_id=1, input_path=src, job_dir=tmp, probe=probe, pieces=pieces,
                    options=EditOptions(audio_mode="studio", zoom=True, color=True), ass_name=None, duration=2.8,
                    noise_floor_db=-60.0, progress=None,
                )
                return out

        with tempfile.TemporaryDirectory() as tmp:
            out = asyncio.run(scenario(Path(tmp)))
            self.assertTrue(out.exists() and out.stat().st_size > 0)
        self.assertEqual(len(graphs), 2)
        self.assertIn("eq=contrast", graphs[0])
        self.assertNotIn("eq=contrast", graphs[1])  # safe mode: no colour, no zoom
        self.assertIn("alimiter", graphs[1])  # loudness was measured first: fixed gain + limiter

    def test_oversized_output_is_reencoded_under_the_limit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            big = Path(tmp) / "big.mp4"
            _make_clip(big, seconds=4.0, crf=0)
            self.assertGreater(big.stat().st_size, 1024 * 1024)
            ed = self._editor(max_output_mb=1)
            asyncio.run(ed._fit_size(big, 4.0, 8000, job_id=1))
            self.assertLessEqual(big.stat().st_size, 1024 * 1024)


if __name__ == "__main__":
    unittest.main()
