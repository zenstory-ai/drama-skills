from __future__ import annotations

import base64
import contextlib
import io
import importlib.util
import json
import mimetypes
import os
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock


SUITE = Path(__file__).resolve().parents[1]
SCRIPT = SUITE / "skills/short-drama-produce/scripts/provider_adapters.py"
SPEC = importlib.util.spec_from_file_location("short_drama_provider_adapters", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
provider_adapters = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(provider_adapters)


class ProviderCompilerTests(unittest.TestCase):
    def reference_binding(self) -> dict[str, object]:
        return {
            "slot_id": "REF-HERO",
            "order": 1,
            "path": "输入/reference.png",
            "label": "女主定妆照",
            "role": "identity",
            "may_control": ["脸型", "发型"],
            "must_not_control": ["构图", "动作"],
        }

    def image_job(self, **parameters: object) -> dict[str, object]:
        return {
            "modality": "image",
            "prompt": "vertical character portrait",
            "references": [],
            "outputs": ["剧集/EP001/制作成果/images/portrait.png"],
            "parameters": parameters,
        }

    def video_job(self, **parameters: object) -> dict[str, object]:
        return {
            "modality": "video",
            "prompt": "slow push in as the evidence is revealed",
            "references": [],
            "outputs": ["剧集/EP001/制作成果/video/shot.mp4"],
            "parameters": parameters,
        }

    def music_job(self, **parameters: object) -> dict[str, object]:
        return {
            "modality": "music",
            "prompt": "restrained urban drama score",
            "references": [],
            "outputs": ["剧集/EP001/制作成果/music/cue.mp3"],
            "parameters": parameters,
        }

    def test_seedance_payload_is_explicit_and_contains_only_proven_fields(self) -> None:
        payload = provider_adapters.compile_seedance_payload(
            self.video_job(duration=5, ratio="9:16"),
            model="account-enabled-endpoint",
            allowed_ratios={"9:16"},
            duration_range=(5, 10),
        )
        self.assertEqual(
            payload,
            {
                "model": "account-enabled-endpoint",
                "content": [
                    {
                        "type": "text",
                        "text": "slow push in as the evidence is revealed",
                    }
                ],
                "ratio": "9:16",
                "duration": 5,
            },
        )

    def test_seedance_fails_closed_on_unproven_or_unsafe_inputs(self) -> None:
        with self.assertRaisesRegex(ValueError, "explicitly configured"):
            provider_adapters.compile_seedance_payload(self.video_job(), model="")
        with self.assertRaisesRegex(ValueError, "supported profile"):
            provider_adapters.compile_seedance_payload(
                self.video_job(ratio="9:16 --seed 4"),
                model="configured",
                allowed_ratios={"9:16"},
            )
        with self.assertRaisesRegex(ValueError, "1 to 30"):
            provider_adapters.compile_seedance_payload(
                self.video_job(duration=31), model="configured"
            )
        with self.assertRaisesRegex(ValueError, "configured model profile"):
            provider_adapters.compile_seedance_payload(
                self.video_job(duration=12),
                model="configured",
                duration_range=(4, 10),
            )
        fallback_seedance = provider_adapters.compile_seedance_payload(
            self.video_job(duration=5, ratio="9:16"), model="configured"
        )
        self.assertEqual(fallback_seedance["duration"], 5)
        self.assertEqual(fallback_seedance["ratio"], "9:16")

        referenced = self.video_job()
        referenced["references"] = ["输入/reference.png"]
        inline = provider_adapters.compile_seedance_payload(
            referenced,
            model="configured",
            reference_urls=["data:image/png;base64,AAAA"],
            reference_roles=["reference_image"],
        )
        self.assertEqual(
            inline["content"][1]["image_url"]["url"], "data:image/png;base64,AAAA"
        )
        with self.assertRaisesRegex(ValueError, "the asset scheme or a base64 data URI"):
            provider_adapters.compile_seedance_payload(
                referenced,
                model="configured",
                reference_urls=["file:///etc/passwd"],
                reference_roles=["reference_image"],
            )
        payload = provider_adapters.compile_seedance_payload(
            referenced,
            model="configured",
            reference_urls=["asset://asset-202608160001-example"],
            reference_roles=["reference_image"],
        )
        self.assertEqual(payload["content"][1]["role"], "reference_image")
        adaptive = provider_adapters.compile_seedance_payload(
            self.video_job(ratio="adaptive"),
            model="configured",
            allowed_ratios={"adaptive"},
        )
        self.assertEqual(adaptive["ratio"], "adaptive")

    def test_provider_prompts_preserve_confirmed_reference_semantics(self) -> None:
        video = self.video_job()
        video["references"] = ["输入/reference.png"]
        video["reference_bindings"] = [self.reference_binding()]
        seedance = provider_adapters.compile_seedance_payload(
            video,
            model="configured",
            reference_urls=["asset://asset-202608160001-example"],
            reference_roles=["reference_image"],
        )
        text = seedance["content"][0]["text"]
        self.assertIn("Reference @图片1 (女主定妆照), role identity", text)
        self.assertIn("May control: 脸型, 发型", text)
        self.assertIn("Must not control: 构图, 动作", text)

        image = self.image_job(model="gpt-image-2.6")
        image["references"] = ["输入/reference.png"]
        image["reference_bindings"] = [self.reference_binding()]
        gpt_image = provider_adapters.compile_openai_image_payload(image)
        self.assertIn("Reference contract:", gpt_image["prompt"])
        self.assertIn("Must not control: 构图, 动作", gpt_image["prompt"])

    def test_minimax_continuation_keeps_both_media_and_uses_prompt_language(self) -> None:
        video = self.video_job(
            duration=6,
            resolution="768P",
            prompt_language="en",
        )
        video["references"] = ["输入/previous.mp4", "输入/previous-tail.png"]
        video["reference_bindings"] = [
            {
                **self.reference_binding(),
                "path": "输入/previous.mp4",
                "role": "continuity_video",
                "label": "上一段实际视频",
            },
            {
                **self.reference_binding(),
                "slot_id": "REF-TAIL",
                "order": 2,
                "path": "输入/previous-tail.png",
                "role": "actual_tail_frame",
                "label": "实际尾帧",
            },
        ]
        payload = provider_adapters.compile_minimax_h3_payload(
            video,
            model="configured",
            reference_urls=[
                "https://media.example/previous.mp4",
                "https://media.example/previous-tail.png",
            ],
            reference_roles=["reference_video", "reference_image"],
            allowed_resolutions={"768P"},
            duration_range=(6, 6),
        )
        text = payload["content"][0]["text"]
        self.assertIn("Reference contract:", text)
        self.assertIn("Reference <Video 1> (上一段实际视频), role continuity_video", text)
        self.assertIn("Reference <Picture 1> (实际尾帧), role actual_tail_frame", text)
        self.assertNotIn("prompt_language", payload)
        self.assertEqual(payload["content"][1]["type"], "video_url")
        self.assertEqual(payload["content"][2]["type"], "image_url")

    def speech_job(self, **parameters: object) -> dict[str, object]:
        return {
            "modality": "tts",
            "prompt": "你们做了多久？",
            "references": [],
            "outputs": ["剧集/EP001/制作成果/voice/line.mp3"],
            "parameters": parameters,
        }

    def test_speech_carries_the_confirmed_voice_and_nothing_invented(self) -> None:
        payload = provider_adapters.compile_minimax_speech_payload(
            self.speech_job(
                model="configured-speech-model",
                voice_id="a-preset-voice",
                emotion="neutral",
                speed=0.95,
            )
        )
        self.assertEqual(payload["voice_setting"]["voice_id"], "a-preset-voice")
        self.assertEqual(payload["voice_setting"]["emotion"], "neutral")
        self.assertEqual(payload["text"], "你们做了多久？")
        self.assertEqual(payload["audio_setting"]["format"], "mp3")

    def test_speech_fails_closed_without_a_confirmed_voice_or_model(self) -> None:
        with self.assertRaisesRegex(ValueError, "explicitly configured"):
            provider_adapters.compile_minimax_speech_payload(
                self.speech_job(voice_id="a-preset-voice")
            )
        with self.assertRaisesRegex(ValueError, "confirmed voice_id"):
            provider_adapters.compile_minimax_speech_payload(
                self.speech_job(model="configured-speech-model")
            )
        with self.assertRaisesRegex(ValueError, "unsupported MiniMax speech emotion"):
            provider_adapters.compile_minimax_speech_payload(
                self.speech_job(
                    model="configured-speech-model",
                    voice_id="a-preset-voice",
                    emotion="愤怒",
                )
            )

    def test_speech_does_not_enumerate_the_voice_catalogue(self) -> None:
        """Which presets an account reaches depends on model and account.

        A list frozen into the adapter would either refuse a voice that works or
        vouch for one that does not, so the document owns the value.
        """

        payload = provider_adapters.compile_minimax_speech_payload(
            self.speech_job(
                model="configured-speech-model",
                voice_id="a-voice-this-file-has-never-heard-of",
            )
        )
        self.assertEqual(
            payload["voice_setting"]["voice_id"], "a-voice-this-file-has-never-heard-of"
        )

    def test_seedance_carries_opening_and_closing_frames(self) -> None:
        """A shot anchors both ends, so both frame roles have to reach the wire.

        The adapter used to accept only the three reference roles, which left the
        closing state — already written in every storyboard entry — with no way
        to be bound.
        """

        video = self.video_job(duration=5, ratio="9:16", prompt_language="zh-CN")
        video["references"] = ["输入/start.png", "输入/end.png", "输入/look.png"]
        video["reference_bindings"] = [
            {**self.reference_binding(), "path": "输入/start.png", "order": 1},
            {**self.reference_binding(), "path": "输入/end.png", "order": 2},
            {**self.reference_binding(), "path": "输入/look.png", "order": 3},
        ]
        payload = provider_adapters.compile_seedance_payload(
            video,
            model="doubao-seedance-2-5-260628",
            reference_urls=[
                "https://media.example/start.png",
                "https://media.example/end.png",
                "https://media.example/look.png",
            ],
            reference_roles=["first_frame", "last_frame", "reference_image"],
            allowed_ratios={"9:16"},
            duration_range=(4, 30),
        )
        roles = [item.get("role") for item in payload["content"][1:]]
        self.assertEqual(roles, ["first_frame", "last_frame", "reference_image"])
        # Frame roles keep counting, so the prose token still names the third
        # picture rather than the first.
        self.assertIn("@图片3", payload["content"][0]["text"])

    def test_seedance_takes_one_frame_of_each_end(self) -> None:
        video = self.video_job(duration=5, ratio="9:16")
        video["references"] = ["输入/a.png", "输入/b.png"]
        video["reference_bindings"] = [
            {**self.reference_binding(), "path": "输入/a.png", "order": 1},
            {**self.reference_binding(), "path": "输入/b.png", "order": 2},
        ]
        with self.assertRaisesRegex(ValueError, "one first_frame"):
            provider_adapters.compile_seedance_payload(
                video,
                model="doubao-seedance-2-5-260628",
                reference_urls=[
                    "https://media.example/a.png",
                    "https://media.example/b.png",
                ],
                reference_roles=["first_frame", "first_frame"],
                allowed_ratios={"9:16"},
                duration_range=(4, 30),
            )

    def test_seedance_does_not_inherit_a_sibling_providers_exclusivity(self) -> None:
        """Frame and reference conditioning together is refused by the other
        provider, on that provider's own reference. Nothing in this one's says
        the same, so the adapter must not invent it here."""

        video = self.video_job(duration=5, ratio="9:16")
        video["references"] = ["输入/start.png", "输入/look.png"]
        video["reference_bindings"] = [
            {**self.reference_binding(), "path": "输入/start.png", "order": 1},
            {**self.reference_binding(), "path": "输入/look.png", "order": 2},
        ]
        payload = provider_adapters.compile_seedance_payload(
            video,
            model="doubao-seedance-2-5-260628",
            reference_urls=[
                "https://media.example/start.png",
                "https://media.example/look.png",
            ],
            reference_roles=["first_frame", "reference_image"],
            allowed_ratios={"9:16"},
            duration_range=(4, 30),
        )
        self.assertEqual(len(payload["content"]), 3)

    def test_seedance_26_specs_keep_endpoint_and_older_profiles_independent(self) -> None:
        compile_job = provider_adapters.compile_seedance_payload
        model = "doubao-seedance-2-6-261215"
        for seconds, resolution in ((-1, "720p"), (4, "1080P"), (30, "4K")):
            body = compile_job(self.video_job(duration=seconds, resolution=resolution), model=model)
            self.assertEqual(body["resolution"], resolution.lower())
            self.assertEqual(body["duration"], seconds)
        self.assertNotIn("resolution", compile_job(self.video_job(), model=model))
        for params in ({"duration": 3}, {"resolution": "480P"}, {"resolution": "8k"},
                       {"resolution": 720}):
            with self.subTest(params=params), self.assertRaises(ValueError):
                compile_job(self.video_job(**params), model=model, duration_range=(1, 30))
        with self.assertRaisesRegex(ValueError, "configured model profile"):
            compile_job(self.video_job(duration=30), model=model, duration_range=(4, 12))
        for other in ("doubao-seedance-2-5-260628", "custom-endpoint"):
            body = compile_job(self.video_job(resolution="480p"), model=other)
            self.assertEqual(body["resolution"], "480p")

    def test_seedance_26_frame_and_omni_inputs(self) -> None:
        def compile_refs(roles, **parameters):
            suffixes = {"reference_audio": "wav", "reference_video": "mp4"}
            job = self.video_job(**parameters)
            job["references"] = [f"{i}.{suffixes.get(role, 'png')}" for i, role in enumerate(roles)]
            return provider_adapters.compile_seedance_payload(
                job, model="doubao-seedance-2-6-261215", reference_roles=roles,
                reference_urls=[f"asset://asset-{i}" for i in range(len(roles))],
            )

        start = ["first_frame"]
        pair = [*start, "last_frame"]
        self.assertNotIn("ratio", compile_refs(start))
        self.assertEqual(compile_refs(pair, ratio="adaptive")["ratio"], "adaptive")
        self.assertEqual(len(compile_refs(["reference_audio"] * 10)["content"]), 11)
        for task, seconds in (("edit", -1), ("extend", 6)):
            body = compile_refs(["reference_video"], ratio="adaptive", duration=seconds,
                                omni_reference_task_type=task)
            self.assertEqual(body["omni_reference_task_type"], task)
        for roles, params in (
            (["last_frame"], {}), (pair, {"ratio": "9:16"}),
            ([*start, "reference_image"], {}), ([*start, "reference_audio"], {}),
            (["reference_audio"] * 11, {}), (["reference_image"] * 31, {}),
            (["reference_video"] * 11, {}),
        ):
            with self.subTest(roles=roles), self.assertRaises(ValueError):
                compile_refs(roles, **params)

    def test_seedance_26_reference_formats(self) -> None:
        for role, path, url in (
            ("reference_audio", "sample.flac", "asset://asset-audio"),
            ("reference_video", "shot.webm", "asset://asset-video"),
            ("reference_video", "shot.mp4", "data:video/mp4;base64,AAAA"),
        ):
            job = self.video_job()
            job["references"] = [path]
            with self.subTest(path=path), self.assertRaises(ValueError):
                provider_adapters.compile_seedance_payload(
                    job, model="doubao-seedance-2-6-261215",
                    reference_roles=[role], reference_urls=[url],
                )

    def test_seedance_2_5_task_types_compile_their_distinct_contracts(self) -> None:
        video = self.video_job(
            duration=20,
            ratio="9:16",
            generate_audio=True,
            omni_reference_task_type="reference",
            prompt_language="zh-CN",
        )
        video["references"] = ["输入/look.png"]
        video["reference_bindings"] = [
            {**self.reference_binding(), "path": "输入/look.png"}
        ]
        reference = provider_adapters.compile_seedance_payload(
            video,
            model="doubao-seedance-2-5-260628",
            reference_urls=["https://media.example/look.png"],
            reference_roles=["reference_image"],
            allowed_ratios={"9:16"},
            duration_range=(4, 30),
        )
        self.assertEqual(reference["duration"], 20)
        self.assertTrue(reference["generate_audio"])
        self.assertEqual(reference["omni_reference_task_type"], "reference")
        self.assertIn("参考 @图片1（女主定妆照），用途：外貌", reference["content"][0]["text"])

        edit = self.video_job(
            duration=-1,
            ratio="adaptive",
            omni_reference_task_type="edit",
        )
        edit["references"] = ["输入/source.mp4"]
        compiled_edit = provider_adapters.compile_seedance_payload(
            edit,
            model="doubao-seedance-2-5-260628",
            reference_urls=["https://media.example/source.mp4"],
            reference_roles=["reference_video"],
            allowed_ratios={"adaptive"},
        )
        self.assertEqual(compiled_edit["duration"], -1)
        with self.assertRaisesRegex(ValueError, "adaptive ratio and duration -1"):
            provider_adapters.compile_seedance_payload(
                {**edit, "parameters": {**edit["parameters"], "duration": 8}},
                model="doubao-seedance-2-5-260628",
                reference_urls=["https://media.example/source.mp4"],
                reference_roles=["reference_video"],
                allowed_ratios={"adaptive"},
                duration_range=(4, 30),
            )

        extend = self.video_job(
            duration=5,
            ratio="adaptive",
            omni_reference_task_type="extend",
            prompt_language="zh-CN",
        )
        extend["references"] = ["输入/previous.mp4", "输入/tail.png"]
        extend["reference_bindings"] = [
            {
                **self.reference_binding(),
                "path": "输入/previous.mp4",
                "label": "上一段实际视频",
                "role": "continuity_video",
            },
            {
                **self.reference_binding(),
                "slot_id": "REF-TAIL",
                "order": 2,
                "path": "输入/tail.png",
                "label": "实际尾帧",
                "role": "actual_tail_frame",
            },
        ]
        compiled_extend = provider_adapters.compile_seedance_payload(
            extend,
            model="doubao-seedance-2-5-260628",
            reference_urls=[
                "https://media.example/previous.mp4",
                "https://media.example/tail.png",
            ],
            reference_roles=["reference_video", "reference_image"],
            allowed_ratios={"adaptive"},
            duration_range=(4, 30),
        )
        extend_text = compiled_extend["content"][0]["text"]
        self.assertIn("输入素材 @视频1（上一段实际视频）", extend_text)
        self.assertIn("输入素材 @图片1（实际尾帧）", extend_text)
        self.assertNotIn("参考 @视频1", extend_text)
        self.assertEqual(compiled_extend["content"][1]["type"], "video_url")
        self.assertEqual(compiled_extend["content"][2]["type"], "image_url")

    def test_provider_rejects_reference_semantics_that_do_not_match_paths(self) -> None:
        image = self.image_job(model="gpt-image-2.6")
        image["references"] = ["输入/another.png"]
        image["reference_bindings"] = [self.reference_binding()]
        with self.assertRaisesRegex(ValueError, "path does not match"):
            provider_adapters.compile_openai_image_payload(image)

    def test_direct_video_model_can_be_written_in_the_confirmed_job(self) -> None:
        seedance = provider_adapters.compile_seedance_payload(
            self.video_job(model=provider_adapters.SEEDANCE_26_MODEL, duration=8),
            model="configured-elsewhere",
        )
        self.assertEqual(seedance["model"], provider_adapters.SEEDANCE_26_MODEL)
        with self.assertRaisesRegex(ValueError, "Seedance 2.6"):
            provider_adapters.compile_seedance_payload(
                self.video_job(model=provider_adapters.SEEDANCE_26_MODEL, duration=3),
                model="configured-elsewhere",
            )
        minimax = provider_adapters.compile_minimax_h3_payload(
            self.video_job(
                model="MiniMax-H3-Max",
                duration=6,
                ratio="9:16",
                resolution="768P",
                prompt_expansion_mode="disabled",
            ),
            model="configured-elsewhere",
        )
        self.assertEqual(minimax["model"], "MiniMax-H3-Max")
        for compile_payload in (
            provider_adapters.compile_seedance_payload,
            provider_adapters.compile_minimax_h3_payload,
        ):
            with self.assertRaisesRegex(ValueError, "explicitly configured"):
                compile_payload(
                    self.video_job(model=" ", duration=6, ratio="9:16", resolution="768P"),
                    model="configured-elsewhere",
                )

    def test_openai_image_payload_matches_the_current_contract(self) -> None:
        payload = provider_adapters.compile_openai_image_payload(
            self.image_job(
                model="gpt-image-2.6",
                size="1152x2048",
                quality="medium",
                background="transparent",
            )
        )
        self.assertEqual(
            payload,
            {
                "model": "gpt-image-2.6",
                "prompt": "vertical character portrait",
                "n": 1,
                "output_format": "png",
                "size": "1152x2048",
                "quality": "medium",
                "background": "transparent",
            },
        )
        # Legacy alias remains callable for backward compatibility.
        alias_payload = provider_adapters.compile_gpt_image_2_payload(
            self.image_job(model="gpt-image-2.6", size="1152x2048")
        )
        self.assertEqual(alias_payload["model"], "gpt-image-2.6")

    def test_openai_image_rejects_unsupported_and_invalid_geometry(self) -> None:
        for parameters in (
            {"background": "neon"},
            {"input_fidelity": "high"},
            {"size": "1023x1024"},
            {"size": "512x512"},
            {"size": "3840x3840"},
        ):
            with self.subTest(parameters=parameters), self.assertRaises(ValueError):
                provider_adapters.compile_openai_image_payload(
                    self.image_job(model="gpt-image-2.6", **parameters)
                )

    def test_minimax_music_payload_uses_configured_model_and_never_invents_duration(
        self,
    ) -> None:
        payload = provider_adapters.compile_minimax_music_payload(
            self.music_job(model="configured-music-model", is_instrumental=True)
        )
        self.assertEqual(
            payload,
            {
                "model": "configured-music-model",
                "prompt": "restrained urban drama score",
                "stream": False,
                "output_format": "hex",
                "audio_setting": {
                    "sample_rate": 44100,
                    "bitrate": 256000,
                    "format": "mp3",
                },
                "lyrics_optimizer": False,
                "is_instrumental": True,
            },
        )
        self.assertNotIn("duration", payload)

    def test_minimax_rejects_tts_missing_lyrics_and_instrumental_lyrics(self) -> None:
        tts = self.music_job(model="configured-music-model", is_instrumental=True)
        tts["modality"] = "tts"
        with self.assertRaisesRegex(ValueError, "music job"):
            provider_adapters.compile_minimax_music_payload(tts)
        with self.assertRaisesRegex(ValueError, "requires confirmed lyrics"):
            provider_adapters.compile_minimax_music_payload(
                self.music_job(model="configured-music-model")
            )
        with self.assertRaisesRegex(ValueError, "must not carry lyrics"):
            provider_adapters.compile_minimax_music_payload(
                self.music_job(
                    model="configured-music-model",
                    is_instrumental=True,
                    lyrics="not allowed",
                )
            )
        with self.assertRaisesRegex(ValueError, "optimizer is forbidden"):
            provider_adapters.compile_minimax_music_payload(
                self.music_job(
                    model="configured-music-model",
                    lyrics_optimizer=True,
                )
            )


    def minimax_video_profile(self) -> dict[str, object]:
        return {
            "allowed_ratios": {"9:16"},
            "allowed_resolutions": {"768P"},
            "duration_range": (4, 15),
        }

    def test_minimax_h3_payload_carries_only_configured_values(self) -> None:
        payload = provider_adapters.compile_minimax_h3_payload(
            self.video_job(duration=6, ratio="9:16", resolution="768P"),
            model="account-enabled-video-model",
            **self.minimax_video_profile(),
        )
        self.assertEqual(
            payload,
            {
                "model": "account-enabled-video-model",
                "content": [
                    {
                        "type": "text",
                        "text": "slow push in as the evidence is revealed",
                    }
                ],
                "duration": 6,
                "resolution": "768P",
                "ratio": "9:16",
            },
        )

    def test_minimax_h3_supports_default_and_narrowed_runtime_profiles(self) -> None:
        job = self.video_job(duration=6, ratio="9:16", resolution="768P")
        with self.assertRaisesRegex(ValueError, "explicitly configured"):
            provider_adapters.compile_minimax_h3_payload(
                job, model="", **self.minimax_video_profile()
            )
        default_payload = provider_adapters.compile_minimax_h3_payload(job, model="m")
        self.assertEqual(default_payload["duration"], 6)
        self.assertEqual(default_payload["ratio"], "9:16")
        self.assertEqual(default_payload["resolution"], "768P")
        with self.assertRaisesRegex(ValueError, "outside the configured model profile"):
            provider_adapters.compile_minimax_h3_payload(
                self.video_job(duration=31, ratio="9:16", resolution="768P"),
                model="m",
            )
        with self.assertRaisesRegex(ValueError, "outside the configured model profile"):
            provider_adapters.compile_minimax_h3_payload(
                self.video_job(duration=30, ratio="9:16", resolution="768P"),
                model="m",
                **self.minimax_video_profile(),
            )
        with self.assertRaisesRegex(ValueError, "outside the configured model profile"):
            provider_adapters.compile_minimax_h3_payload(
                job,
                model="m",
                allowed_ratios={"16:9"},
            )
        with self.assertRaisesRegex(ValueError, "outside the configured model profile"):
            provider_adapters.compile_minimax_h3_payload(
                job,
                model="m",
                allowed_resolutions={"480P"},
            )
        with self.assertRaisesRegex(ValueError, "outside the supported profile"):
            provider_adapters.compile_minimax_h3_payload(
                self.video_job(duration=6, ratio="9:16", resolution="8K"),
                model="m",
                **self.minimax_video_profile(),
            )

    def test_openai_image_supports_batch_outputs_up_to_sixteen(self) -> None:
        batch_job = {
            **self.image_job(model="gpt-image-2.6", size="1024x1536"),
            "outputs": [
                f"剧集/EP001/制作成果/images/candidate-{index}.png"
                for index in range(1, 4)
            ],
        }
        payload = provider_adapters.compile_openai_image_payload(batch_job)
        self.assertEqual(payload["n"], 3)
        self.assertEqual(payload["output_format"], "png")

        mixed = {
            **batch_job,
            "outputs": [
                "剧集/EP001/制作成果/images/a.png",
                "剧集/EP001/制作成果/images/b.webp",
            ],
        }
        with self.assertRaisesRegex(ValueError, "share an output format"):
            provider_adapters.compile_openai_image_payload(mixed)

        too_many = {
            **batch_job,
            "outputs": [
                f"剧集/EP001/制作成果/images/c-{index}.png" for index in range(17)
            ],
        }
        with self.assertRaisesRegex(ValueError, "at most 16 outputs"):
            provider_adapters.compile_openai_image_payload(too_many)

        multi_video = {
            **self.video_job(duration=5, ratio="9:16"),
            "outputs": ["制作成果/a.mp4", "制作成果/b.mp4"],
        }
        with self.assertRaisesRegex(ValueError, "exactly one output"):
            provider_adapters.compile_seedance_payload(multi_video, model="m")

    def test_native_multimodal_prompts_do_not_append_duplicate_reference_tail(
        self,
    ) -> None:
        h3_prompt = (
            "retention_analysis:\n"
            "  anchors: [<Picture 1> protagonist look, <Audio 1> protagonist voice]\n"
            "shot_timeline:\n"
            "  0-5s: <Picture 1> speaks with <Audio 1>."
        )
        h3_job = {
            **self.video_job(
                duration=5,
                ratio="9:16",
                resolution="768P",
                prompt_language="zh-CN",
            ),
            "prompt": h3_prompt,
            "references": ["输入/look.png", "输入/voice.wav"],
            "reference_bindings": [
                {
                    **self.reference_binding(),
                    "path": "输入/look.png",
                    "role": "reference_image",
                },
                {
                    "slot_id": "REF-VOICE",
                    "order": 2,
                    "path": "输入/voice.wav",
                    "label": "音色参考",
                    "role": "reference_audio",
                    "character": "女主",
                    "may_control": ["音色"],
                    "must_not_control": ["台词"],
                },
            ],
        }
        h3_payload = provider_adapters.compile_minimax_h3_payload(
            h3_job,
            model="m",
            reference_urls=[
                "https://cdn.example/look.png",
                "https://cdn.example/voice.wav",
            ],
            reference_roles=["reference_image", "reference_audio"],
        )
        self.assertEqual(h3_payload["content"][0]["text"], h3_prompt)

        seedance_prompt = "@图片1 中的女主转身推门，用 @音频1 的声线低声开口。"
        seedance_job = {
            **h3_job,
            "prompt": seedance_prompt,
            "parameters": {"duration": 5, "ratio": "9:16", "prompt_language": "zh-CN"},
        }
        seedance_payload = provider_adapters.compile_seedance_payload(
            seedance_job,
            model="m",
            reference_urls=[
                "https://cdn.example/look.png",
                "https://cdn.example/voice.wav",
            ],
            reference_roles=["reference_image", "reference_audio"],
        )
        self.assertEqual(seedance_payload["content"][0]["text"], seedance_prompt)

        partial_seedance = {
            **seedance_job,
            "prompt": "@图片1 中的女主转身推门。",
        }
        partial_payload = provider_adapters.compile_seedance_payload(
            partial_seedance,
            model="m",
            reference_urls=[
                "https://cdn.example/look.png",
                "https://cdn.example/voice.wav",
            ],
            reference_roles=["reference_image", "reference_audio"],
        )
        self.assertIn("参考约束：", partial_payload["content"][0]["text"])
        self.assertIn("@音频1", partial_payload["content"][0]["text"])

    def test_minimax_h3_text_to_video_needs_a_concrete_ratio(self) -> None:
        with self.assertRaisesRegex(ValueError, "requires an explicit ratio"):
            provider_adapters.compile_minimax_h3_payload(
                self.video_job(duration=6, resolution="768P"),
                model="m",
                **self.minimax_video_profile(),
            )
        with self.assertRaisesRegex(ValueError, "adaptive ratio"):
            provider_adapters.compile_minimax_h3_payload(
                self.video_job(duration=6, ratio="adaptive", resolution="768P"),
                model="m",
                allowed_ratios={"adaptive"},
                allowed_resolutions={"768P"},
                duration_range=(4, 15),
            )

    def test_minimax_h3_references_need_a_hosted_uri_and_a_declared_role(self) -> None:
        job = {
            **self.video_job(duration=6, resolution="768P"),
            "references": ["输入/first.png"],
            "reference_bindings": [
                {
                    **self.reference_binding(),
                    "path": "输入/first.png",
                    "role": "start_frame",
                }
            ],
        }
        payload = provider_adapters.compile_minimax_h3_payload(
            job,
            model="m",
            reference_urls=["https://cdn.example/first.png"],
            reference_roles=["first_frame"],
            **self.minimax_video_profile(),
        )
        self.assertEqual(
            payload["content"][1],
            {
                "type": "image_url",
                "image_url": {"url": "https://cdn.example/first.png"},
                "role": "first_frame",
            },
        )
        self.assertNotIn("ratio", payload)
        inline = provider_adapters.compile_minimax_h3_payload(
            job,
            model="m",
            reference_urls=["data:image/png;base64,AAAA"],
            reference_roles=["first_frame"],
            **self.minimax_video_profile(),
        )
        self.assertEqual(
            inline["content"][1]["image_url"]["url"], "data:image/png;base64,AAAA"
        )
        with self.assertRaisesRegex(
            ValueError, "the mm_file scheme or a base64 data URI"
        ):
            provider_adapters.compile_minimax_h3_payload(
                job,
                model="m",
                reference_urls=["file:///etc/passwd"],
                reference_roles=["first_frame"],
                **self.minimax_video_profile(),
            )
        with self.assertRaisesRegex(ValueError, "unsupported MiniMax reference role"):
            provider_adapters.compile_minimax_h3_payload(
                job,
                model="m",
                reference_urls=["https://cdn.example/first.png"],
                reference_roles=["identity"],
                **self.minimax_video_profile(),
            )

    def test_minimax_h3_rejects_mixed_frame_and_reference_modes(self) -> None:
        job = {
            **self.video_job(duration=6, resolution="768P"),
            "references": ["输入/previous.mp4", "输入/tail.png"],
        }
        with self.assertRaisesRegex(ValueError, "cannot be mixed"):
            provider_adapters.compile_minimax_h3_payload(
                job,
                model="m",
                reference_urls=[
                    "https://media.example/previous.mp4",
                    "https://media.example/tail.png",
                ],
                reference_roles=["reference_video", "first_frame"],
                **self.minimax_video_profile(),
            )
    def test_minimax_h3_refuses_a_prompt_beyond_the_provider_limit(self) -> None:
        long_job = {
            **self.video_job(duration=6, ratio="9:16", resolution="768P"),
            "prompt": "a" * (provider_adapters.MINIMAX_VIDEO_PROMPT_LIMIT + 1),
        }
        with self.assertRaisesRegex(ValueError, "exceeds the provider limit"):
            provider_adapters.compile_minimax_h3_payload(
                long_job, model="m", **self.minimax_video_profile()
            )


class ProviderRuntimeTests(unittest.TestCase):
    def test_http_failures_expose_only_stable_whitelisted_evidence(self) -> None:
        cases = (
            (401, "authentication", False),
            (429, "rate_limit", True),
            (503, "server", True),
        )
        for status, category, retryable in cases:
            with self.subTest(status=status):
                error = urllib.error.HTTPError(
                    "https://api.openai.com/v1/images/generations",
                    status,
                    "secret provider message",
                    {
                        "x-request-id": f"req_{status}",
                        "authorization": "Bearer credential-must-not-appear",
                    },
                    io.BytesIO(
                        json.dumps(
                            {
                                "error": {
                                    "code": "rate_limit_exceeded",
                                    "message": "credential-must-not-appear",
                                }
                            }
                        ).encode()
                    ),
                )
                public = provider_adapters._http_failure(
                    "openai-image", error
                ).public("openai-image")
                error.close()
                self.assertEqual(public["http_status"], status)
                self.assertEqual(public["category"], category)
                self.assertEqual(public["retryable"], retryable)
                self.assertEqual(public["code"], "rate_limit_exceeded")
                self.assertEqual(public["request_id"], f"req_{status}")
                self.assertNotIn("message", public)
                self.assertNotIn("credential", json.dumps(public))

    def test_each_runtime_maps_a_successful_offline_response(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            common_env = {
                "ARK_API_KEY": "ark-secret",
                "SEEDANCE_MODEL": "configured-endpoint",
                "OPENAI_API_KEY": "openai-secret",
                "OPENAI_IMAGE_MODEL": "gpt-image-2.6",
                "MINIMAX_API_KEY": "minimax-secret",
                "MINIMAX_MUSIC_MODEL": "configured-music-model",
            }
            with mock.patch.dict(os.environ, common_env, clear=False):
                with mock.patch.object(
                    provider_adapters,
                    "_request_json",
                    side_effect=[
                        ({"id": "seedance-task"}, {}),
                        (
                            {
                                "status": "succeeded",
                                "content": {"video_url": "https://cdn.example/shot.mp4"},
                            },
                            {},
                        ),
                    ],
                ), mock.patch.object(
                    provider_adapters,
                    "_download",
                    return_value=root / "shot.mp4",
                ):
                    path, task_id = provider_adapters._run_seedance(
                        {
                            "modality": "video",
                            "prompt": "camera holds",
                            "references": [],
                            "outputs": ["制作成果/shot.mp4"],
                            "parameters": {},
                            "project_root": str(root),
                            "output_root": str(root),
                        }
                    )
                    self.assertEqual((path, task_id), (root / "shot.mp4", "seedance-task"))

                with mock.patch.object(
                    provider_adapters,
                    "_request_json",
                    return_value=(
                        {
                            "data": [
                                {
                                    "b64_json": base64.b64encode(
                                        b"\x89PNG\r\n\x1a\ncontent"
                                    ).decode()
                                }
                            ]
                        },
                        {"x-request-id": "openai-request"},
                    ),
                ):
                    path, request_id = provider_adapters._run_openai(
                        {
                            "modality": "image",
                            "prompt": "portrait",
                            "references": [],
                            "outputs": ["制作成果/portrait.png"],
                            "parameters": {},
                            "project_root": str(root),
                            "output_root": str(root),
                        }
                    )
                    self.assertTrue(path.read_bytes().startswith(b"\x89PNG"))
                    self.assertEqual(request_id, "openai-request")

                with mock.patch.object(
                    provider_adapters,
                    "_request_json",
                    return_value=(
                        {
                            "data": {"audio": b"ID3music".hex(), "status": 2},
                            "trace_id": "minimax-trace",
                            "base_resp": {"status_code": 0},
                        },
                        {},
                    ),
                ):
                    path, trace_id = provider_adapters._run_minimax(
                        {
                            "modality": "music",
                            "prompt": "score",
                            "references": [],
                            "outputs": ["制作成果/cue.mp3"],
                            "parameters": {"is_instrumental": True},
                            "project_root": str(root),
                            "output_root": str(root),
                        }
                    )
                    self.assertEqual(path.read_bytes(), b"ID3music")
                    self.assertEqual(trace_id, "minimax-trace")

    def test_minimax_video_runtime_maps_a_successful_offline_response(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            environment = {
                "MINIMAX_API_KEY": "minimax-secret",
                "MINIMAX_VIDEO_MODEL": "configured-video-model",
                "MINIMAX_VIDEO_RESOLUTIONS": "768P",
                "MINIMAX_VIDEO_RATIOS": "9:16",
                "MINIMAX_VIDEO_MIN_DURATION": "4",
                "MINIMAX_VIDEO_MAX_DURATION": "15",
            }
            job = {
                "modality": "video",
                "prompt": "camera holds",
                "references": [],
                "outputs": ["制作成果/shot.mp4"],
                "parameters": {"duration": 6, "ratio": "9:16", "resolution": "768P"},
                "project_root": str(root),
                "output_root": str(root),
            }
            with mock.patch.dict(os.environ, environment, clear=False):
                with mock.patch.object(
                    provider_adapters,
                    "_request_json",
                    side_effect=[
                        ({"task_id": "minimax-video-task"}, {}),
                        ({"task": {"status": "running"}}, {}),
                        (
                            {
                                "task": {
                                    "status": "succeeded",
                                    "content": {"url": "https://cdn.example/shot.mp4"},
                                }
                            },
                            {},
                        ),
                    ],
                ), mock.patch.object(
                    provider_adapters, "_download", return_value=root / "shot.mp4"
                ), mock.patch.object(provider_adapters.time, "sleep"):
                    path, task_id = provider_adapters._run_minimax_video(job)
                self.assertEqual((path, task_id), (root / "shot.mp4", "minimax-video-task"))

                with mock.patch.object(
                    provider_adapters,
                    "_request_json",
                    side_effect=[
                        ({"task_id": "minimax-video-task"}, {}),
                        ({"task": {"status": "surprising"}}, {}),
                    ],
                ), mock.patch.object(provider_adapters.time, "sleep"):
                    with self.assertRaises(provider_adapters.AdapterFailure) as raised:
                        provider_adapters._run_minimax_video(job)
                self.assertEqual(
                    raised.exception.public("minimax-h3")["code"], "unknown_task_status"
                )

    def test_video_pollers_ride_out_a_short_outage_and_main_reports_the_model(self) -> None:
        mp4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 32
        outage = {"retryable": True, "category": "server", "code": "http_503", "http_status": 503}
        cases: tuple[tuple[str, str, dict[str, str], dict[str, object], dict[str, object]], ...] = (
            (
                "seedance",
                "id",
                {"ARK_API_KEY": "k", "SEEDANCE_MODEL": "from-env"},
                {"status": "running"},
                {"status": "succeeded", "content": {"video_url": "https://cdn.example/a.mp4"}},
            ),
            (
                "minimax-h3",
                "task_id",
                {"MINIMAX_API_KEY": "k", "MINIMAX_VIDEO_MODEL": "from-env"},
                {"task": {"status": "running"}},
                {"task": {"status": "succeeded", "content": {"url": "https://cdn.example/a.mp4"}}},
            ),
        )
        for provider, id_field, env, running, done in cases:
            for failures, model in ((3, None), (4, "from-job")):
                with self.subTest(provider=provider, failures=failures), (
                    tempfile.TemporaryDirectory()
                ) as directory:
                    replies: list[object] = [
                        {id_field: "task-1"},
                        running,
                        *(
                            provider_adapters.AdapterFailure("down", **outage)
                            for _ in range(failures)
                        ),
                        done,
                    ]

                    def answer(
                        *_: object, replies: list[object] = replies, **__: object
                    ) -> tuple[object, dict[str, str]]:
                        reply = replies.pop(0)
                        if isinstance(reply, Exception):
                            raise reply
                        return reply, {}

                    parameters = {"duration": 6, "ratio": "9:16", "resolution": "720p"}
                    if provider == "minimax-h3":
                        parameters["resolution"] = "768P"
                    if model:
                        parameters["model"] = model
                    handle = Path(directory) / "handle.json"
                    job = {
                        "modality": "video",
                        "prompt": "slow push in",
                        "references": [],
                        "outputs": ["制作成果/shot.mp4"],
                        "parameters": parameters,
                        "project_root": directory,
                        "output_root": directory,
                        "handle_path": str(handle),
                    }
                    stdout = io.StringIO()
                    with mock.patch.dict(os.environ, env, clear=False), mock.patch.object(
                        provider_adapters, "_request_json", side_effect=answer
                    ), mock.patch.object(
                        provider_adapters,
                        "_open",
                        return_value=io.BytesIO(mp4),
                    ), mock.patch.object(provider_adapters.time, "sleep"), mock.patch.object(
                        sys, "stdin", io.StringIO(json.dumps(job))
                    ), mock.patch.object(sys, "stdout", stdout), mock.patch.object(
                        sys, "stderr", io.StringIO()
                    ):
                        exit_code = provider_adapters.main([provider])
                    result = json.loads(stdout.getvalue())
                    self.assertEqual(
                        json.loads(handle.read_text(encoding="utf-8")),
                        {"provider_job_id": "task-1", "model": model or "from-env"},
                    )
                    if failures <= provider_adapters.POLL_MAX_TRANSIENT_ERRORS:
                        self.assertEqual(exit_code, 0, result)
                        self.assertEqual(result["model"], "from-env")
                    else:
                        self.assertEqual(exit_code, 1)
                        self.assertTrue(result["error"]["retryable"])

    def test_a_task_the_provider_ended_is_told_apart_from_a_lost_query(self) -> None:
        job = {"modality": "video", "outputs": ["制作成果/shot.mp4"]}
        shared = {"base": "https://api.example", "token": "k", "task_id": "t-1"}
        cases: tuple[tuple[str, dict[str, object], str | None], ...] = (
            ("_poll_seedance", {"status": "failed", "error": {"message": "审核未通过"}}, "审核未通过"),
            ("_poll_seedance", {"status": "expired"}, None),
            ("_poll_minimax_video", {"task": {"status": "failed"}}, None),
            (
                "_poll_hiapi",
                {"data": {"status": "fail", "error": {"code": "X", "message": "审核未通过"}}},
                "审核未通过",
            ),
        )
        for poll, document, detail in cases:
            with self.subTest(poll=poll, document=document), mock.patch.object(
                provider_adapters, "_request_json", return_value=(document, {})
            ), self.assertRaises(provider_adapters.AdapterFailure) as raised:
                getattr(provider_adapters, poll)(job, **shared)
            public = raised.exception.public("fixture")
            self.assertIs(public["task_finished"], True)
            self.assertEqual(public.get("detail"), detail)
        lost = provider_adapters.AdapterFailure("denied", code="http_403", http_status=403)
        for poll in ("_poll_seedance", "_poll_minimax_video", "_poll_hiapi"):
            with self.subTest(lost=poll), mock.patch.object(
                provider_adapters, "_request_json", side_effect=lost
            ), self.assertRaises(provider_adapters.AdapterFailure) as raised:
                getattr(provider_adapters, poll)(job, **shared)
            self.assertNotIn("task_finished", raised.exception.public("fixture"))

    def test_minimax_video_runtime_refuses_an_invalid_profile(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            job = {
                "modality": "video",
                "prompt": "camera holds",
                "references": [],
                "outputs": ["制作成果/shot.mp4"],
                "parameters": {"duration": 6, "ratio": "9:16", "resolution": "768P"},
                "project_root": str(root),
                "output_root": str(root),
            }
            broken = {
                "MINIMAX_API_KEY": "minimax-secret",
                "MINIMAX_VIDEO_MODEL": "configured-video-model",
                "MINIMAX_VIDEO_RESOLUTIONS": "4K",
                "MINIMAX_VIDEO_MIN_DURATION": "4",
                "MINIMAX_VIDEO_MAX_DURATION": "15",
            }
            with mock.patch.dict(os.environ, broken, clear=False):
                with self.assertRaises(provider_adapters.AdapterFailure) as raised:
                    provider_adapters._run_minimax_video(job)
            self.assertEqual(
                raised.exception.public("minimax-h3")["code"], "invalid_model_profile"
            )

    def test_local_project_references_are_sent_inline(self) -> None:
        """Issue #95: a project image had no way to reach either video provider.

        Both document a base64 data URI as an accepted media input, so the file
        the creator bound is sent directly instead of demanding an upload host
        the suite never provided.
        """
        png = (
            b"\x89PNG\r\n\x1a\n" + b"\x00" * 24
        )
        for provider, runner, env, role, parameters in (
            (
                "Seedance",
                provider_adapters._run_seedance,
                {
                    "ARK_API_KEY": "secret",
                    "SEEDANCE_MODEL": "configured",
                    "SEEDANCE_ALLOWED_RATIOS": "9:16",
                    "SEEDANCE_MIN_DURATION": "4",
                    "SEEDANCE_MAX_DURATION": "15",
                },
                "reference_image",
                {"duration": 5, "ratio": "9:16"},
            ),
            (
                "MiniMax",
                provider_adapters._run_minimax_video,
                {
                    "MINIMAX_API_KEY": "secret",
                    "MINIMAX_VIDEO_MODEL": "configured",
                    "MINIMAX_VIDEO_RESOLUTIONS": "768P",
                    "MINIMAX_VIDEO_RATIOS": "9:16",
                    "MINIMAX_VIDEO_MIN_DURATION": "4",
                    "MINIMAX_VIDEO_MAX_DURATION": "15",
                },
                "first_frame",
                {"duration": 5, "ratio": "9:16", "resolution": "768P"},
            ),
        ):
            with self.subTest(provider=provider), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                (root / "reference.png").write_bytes(png)
                job = {
                    "modality": "video",
                    "prompt": "camera holds",
                    "references": ["reference.png"],
                    "reference_bindings": [
                        {
                            "slot_id": "REF-A",
                            "order": 1,
                            "path": "reference.png",
                            "label": "参考图",
                            "role": role,
                            "may_control": ["身份"],
                            "must_not_control": ["构图"],
                        }
                    ],
                    "outputs": ["制作成果/shot.mp4"],
                    "parameters": parameters,
                    "project_root": str(root),
                }
                captured: dict[str, object] = {}

                def fake_request(url, _captured=captured, **kwargs):  # type: ignore[no-untyped-def]
                    _captured["body"] = kwargs.get("body")
                    raise provider_adapters.AdapterFailure("stop after compile")

                with mock.patch.dict(os.environ, env, clear=False), mock.patch.object(
                    provider_adapters, "_request_json", fake_request
                ):
                    with self.assertRaisesRegex(
                        provider_adapters.AdapterFailure, "stop after compile"
                    ):
                        runner(job)
                body = captured["body"]
                assert isinstance(body, dict)
                urls = [
                    item[item["type"]]["url"]
                    for item in body["content"]
                    if item["type"] != "text"
                ]
                self.assertEqual(len(urls), 1)
                self.assertTrue(urls[0].startswith("data:image/png;base64,"))

    def test_inline_references_are_bounded_and_type_checked(self) -> None:
        """Inlining reads local bytes, so the guards have to hold at that edge."""
        limits = provider_adapters.INLINE_REFERENCE_LIMITS
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            good = root / "frame.png"
            good.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 24)
            lying = root / "frame2.png"
            lying.write_bytes(b"\xff\xd8\xff" + b"\x00" * 24)
            empty = root / "frame3.png"
            empty.write_bytes(b"")
            wrong_kind = root / "clip.mp4"
            wrong_kind.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 16)

            urls = provider_adapters._inline_reference_urls(
                [good], ["reference_image"],
                allowed=provider_adapters.SEEDANCE_REFERENCE_ROLES,
                provider="Seedance",
            )
            self.assertTrue(urls[0].startswith("data:image/png;base64,"))

            for label, paths, roles, expected in (
                ("bytes do not match the suffix", [lying], ["reference_image"], "target media type"),
                ("empty file", [empty], ["reference_image"], "reference is empty"),
                (
                    "video bound to an image role",
                    [wrong_kind],
                    ["reference_image"],
                    "does not accept a .mp4 file",
                ),
            ):
                with self.subTest(case=label):
                    with self.assertRaisesRegex(
                        provider_adapters.AdapterFailure, expected
                    ):
                        provider_adapters._inline_reference_urls(
                            paths, roles,
                            allowed=provider_adapters.SEEDANCE_REFERENCE_ROLES,
                            provider="Seedance",
                        )

            oversized = root / "big.png"
            oversized.write_bytes(
                b"\x89PNG\r\n\x1a\n" + b"\x00" * limits["image_url"]
            )
            with self.assertRaisesRegex(
                provider_adapters.AdapterFailure, "exceeds the 30MB inline limit"
            ):
                provider_adapters._inline_reference_urls(
                    [oversized], ["reference_image"],
                    allowed=provider_adapters.SEEDANCE_REFERENCE_ROLES,
                    provider="Seedance",
                )

    def test_minimax_polls_the_official_query_endpoint(self) -> None:
        """Issue #95: the task was created and generated, then never retrieved.

        The official query path is `/query/video_generation/{id}`; this adapter
        polled `/video_generation/{id}`, which never reports a terminal state.
        """
        png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 24
        mp4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 16
        requested: list[tuple[str, str]] = []

        class Response:
            def __init__(self, payload: bytes) -> None:
                self._payload = payload
                self.headers = {}

            def __enter__(self):  # type: ignore[no-untyped-def]
                return self

            def __exit__(self, *exc: object) -> bool:
                return False

            def read(self, *_: object) -> bytes:
                payload, self._payload = self._payload, b""
                return payload

        def fake_urlopen(request, timeout=None):  # type: ignore[no-untyped-def]
            url = request if isinstance(request, str) else request.full_url
            method = "GET" if isinstance(request, str) else request.method
            requested.append((method, url))
            if url.endswith("/video_generation") and method == "POST":
                return Response(b'{"task_id": "task-1"}')
            if "/query/video_generation/task-1" in url:
                return Response(
                    b'{"task": {"status": "succeeded",'
                    b' "content": {"url": "https://cdn.example/out.mp4"}}}'
                )
            if url == "https://cdn.example/out.mp4":
                return Response(mp4)
            raise AssertionError(f"unexpected request: {method} {url}")

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "reference.png").write_bytes(png)
            outputs = root / "out"
            outputs.mkdir()
            job = {
                "modality": "video",
                "prompt": "camera holds",
                "references": ["reference.png"],
                "reference_bindings": [
                    {
                        "slot_id": "REF-A",
                        "order": 1,
                        "path": "reference.png",
                        "label": "起始帧",
                        "role": "first_frame",
                        "may_control": ["起始构图"],
                        "must_not_control": ["动作"],
                    }
                ],
                "outputs": ["制作成果/shot.mp4"],
                "parameters": {"duration": 5, "resolution": "768P"},
                "project_root": str(root),
                "output_root": str(outputs),
            }
            environment = {
                "MINIMAX_API_KEY": "secret",
                "MINIMAX_VIDEO_MODEL": "configured",
                "MINIMAX_VIDEO_RESOLUTIONS": "768P",
                "MINIMAX_VIDEO_MIN_DURATION": "4",
                "MINIMAX_VIDEO_MAX_DURATION": "15",
            }
            with mock.patch.dict(os.environ, environment, clear=False), mock.patch.object(
                provider_adapters, "_open", fake_urlopen
            ):
                path, task_id = provider_adapters._run_minimax_video(job)
            self.assertEqual(task_id, "task-1")
            self.assertEqual(path.read_bytes(), mp4)

        self.assertEqual(
            requested[0],
            ("POST", "https://api.minimax.io/v2/video_generation"),
        )
        self.assertEqual(
            requested[1],
            ("GET", "https://api.minimax.io/v2/query/video_generation/task-1"),
        )
        create = requested[0]
        self.assertNotIn("/query/", create[1])

    def test_a_reference_without_a_declared_role_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "reference.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 24)
            with mock.patch.dict(
                os.environ,
                {"ARK_API_KEY": "secret", "SEEDANCE_MODEL": "configured"},
                clear=False,
            ):
                with self.assertRaisesRegex(
                    provider_adapters.AdapterFailure, "reference_bindings entry each"
                ):
                    provider_adapters._run_seedance(
                        {
                            "modality": "video",
                            "prompt": "camera holds",
                            "references": ["reference.png"],
                            "outputs": ["制作成果/shot.mp4"],
                            "parameters": {},
                            "project_root": str(root),
                        }
                    )

    def test_provider_output_must_match_the_confirmed_media_type(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(
                provider_adapters.AdapterFailure, "target media type"
            ):
                provider_adapters._temporary_output(
                    {"output_root": directory},
                    "制作成果/frame.png",
                    b"not-a-png",
                )

    def test_multipart_references_are_bounded_and_read_from_pinned_files(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "reference.png"
            valid_png = b"\x89PNG\r\n\x1a\nsmall-image"
            path.write_bytes(valid_png)
            encoded, content_type = provider_adapters._multipart(
                {"model": "gpt-image-2.6"}, [path]
            )
            self.assertIn(valid_png, encoded)
            self.assertTrue(content_type.startswith("multipart/form-data; boundary="))
            with mock.patch.object(provider_adapters, "MAX_REFERENCE_BYTES", 4):
                with self.assertRaisesRegex(ValueError, "size limit"):
                    provider_adapters._multipart({}, [path])

    def test_reference_bytes_survive_a_text_mode_descriptor(self) -> None:
        # 回归：_read_reference 曾用 os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        # 打开描述符。Windows 没有 O_BINARY 时那是文本模式的描述符——os.read 会
        # 把每个 \r\n 折成 \n，并在第一个 0x1A（DOS 文件结束符）处停住。PNG 签名
        # 是 89 50 4E 47 0D 0A 1A 0A，第七个字节正是 0x1A，于是每张参考图都以
        # 5 字节送到 gpt-image-2，供应商回 invalid_image_file / HTTP 400，
        # references 与 reference_bindings 在这个平台上从未成功过。
        #
        # POSIX 没有文本模式，直接断言读回的字节数无法在这里变红。所以本例把
        # O_BINARY 立成一个真实常量，并让 os.read 在调用方没有点名二进制时按
        # Windows CRT 的方式截断：断言的是这段代码有没有「要求」二进制模式。
        payload = b"\x89PNG\r\n\x1a\nIHDR\r\ntail"
        native_binary = getattr(os, "O_BINARY", 0)
        probe = native_binary or 0x8000  # MSVC CRT 的 _O_BINARY
        real_open, real_read = os.open, os.read
        text_mode: set[int] = set()

        def fake_open(target, flags, *args, **kwargs):  # type: ignore[no-untyped-def]
            descriptor = real_open(
                target, (flags & ~probe) | native_binary, *args, **kwargs
            )
            if not flags & probe:
                text_mode.add(descriptor)
            return descriptor

        def fake_read(descriptor: int, length: int) -> bytes:
            data = real_read(descriptor, length)
            if descriptor in text_mode:
                return data.replace(b"\r\n", b"\n").split(b"\x1a", 1)[0]
            return data

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "reference.png"
            path.write_bytes(payload)
            with mock.patch.object(os, "O_BINARY", probe, create=True), mock.patch.object(
                os, "open", fake_open
            ), mock.patch.object(os, "read", fake_read):
                content = provider_adapters._read_reference(path)
        self.assertEqual(content, payload)

    def test_cli_safe_failure_and_argument_validation_do_not_expose_credentials(
        self,
    ) -> None:
        missing_provider = subprocess.run(
            [sys.executable, str(SCRIPT)],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(missing_provider.returncode, 0)

        removed_selftest = subprocess.run(
            [sys.executable, str(SCRIPT), "--selftest"],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(removed_selftest.returncode, 0)

        secret = "credential-must-not-appear"
        env = os.environ.copy()
        env["OPENAI_API_KEY"] = secret
        for subcommand in ("openai-image", "gpt-image-2"):
            with self.subTest(subcommand=subcommand):
                failed = subprocess.run(
                    [sys.executable, str(SCRIPT), subcommand],
                    input=json.dumps({"modality": "video"}),
                    env=env,
                    check=False,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(failed.returncode, 1)
                public = json.loads(failed.stdout)
                self.assertEqual(
                    public,
                    {
                        "error": {
                            "provider": "openai-image",
                            "category": "invalid_request",
                            "code": "invalid_job",
                            "retryable": False,
                            "submitted": False,
                            "detail": "adapter requires a image job",
                        }
                    },
                )
                self.assertEqual(failed.stderr.strip(), "provider adapter failed safely")
                self.assertNotIn(secret, failed.stdout)
                self.assertNotIn(secret, failed.stderr)

        malformed = subprocess.run(
            [sys.executable, str(SCRIPT), "openai-image"],
            input="{not-json",
            env=env,
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(malformed.returncode, 1)
        self.assertEqual(
            json.loads(malformed.stdout),
            {
                "error": {
                    "provider": "openai-image",
                    "category": "invalid_request",
                    "code": "invalid_job",
                    "retryable": False,
                    "submitted": False,
                }
            },
        )
        self.assertEqual(malformed.stderr.strip(), "provider adapter failed safely")
        self.assertNotIn(secret, malformed.stdout)
        self.assertNotIn(secret, malformed.stderr)

        # Missing OPENAI_IMAGE_MODEL / MINIMAX_MUSIC_MODEL fails closed before submitting.
        clean_cli_env = {
            k: v
            for k, v in env.items()
            if k not in {"OPENAI_IMAGE_MODEL", "MINIMAX_MUSIC_MODEL"}
        }
        clean_cli_env["MINIMAX_API_KEY"] = secret
        for subcommand, job_payload in (
            (
                "openai-image",
                {
                    "modality": "image",
                    "prompt": "portrait",
                    "references": [],
                    "outputs": ["制作成果/out.png"],
                    "parameters": {},
                },
            ),
            (
                "minimax-music",
                {
                    "modality": "music",
                    "prompt": "score",
                    "references": [],
                    "outputs": ["制作成果/cue.mp3"],
                    "parameters": {"is_instrumental": True},
                },
            ),
        ):
            with self.subTest(missing_model=subcommand):
                missing_model = subprocess.run(
                    [sys.executable, str(SCRIPT), subcommand],
                    input=json.dumps(job_payload),
                    env=clean_cli_env,
                    check=False,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(missing_model.returncode, 1)
                missing_err = json.loads(missing_model.stdout)["error"]
                self.assertEqual(missing_err["provider"], subcommand)
                self.assertFalse(missing_err["submitted"])
                self.assertIn("explicitly configured", missing_err["detail"])
                self.assertNotIn(secret, missing_model.stdout)

    def test_openai_runtime_writes_multiple_requested_images_and_minimax_env_defaults(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            png_a = b"\x89PNG\r\n\x1a\nfirst"
            png_b = b"\x89PNG\r\n\x1a\nsecond"
            with mock.patch.dict(
                os.environ,
                {"OPENAI_API_KEY": "openai-secret", "OPENAI_IMAGE_MODEL": "gpt-image-2.6"},
                clear=False,
            ), mock.patch.object(
                provider_adapters,
                "_request_json",
                return_value=(
                    {
                        "data": [
                            {"b64_json": base64.b64encode(png_a).decode()},
                            {"b64_json": base64.b64encode(png_b).decode()},
                        ]
                    },
                    {"x-request-id": "req-multi"},
                ),
            ):
                paths, request_id = provider_adapters._run_openai(
                    {
                        "modality": "image",
                        "prompt": "two variations",
                        "references": [],
                        "outputs": ["制作成果/a.png", "制作成果/b.png"],
                        "parameters": {},
                        "project_root": str(root),
                        "output_root": str(root),
                    }
                )
            assert isinstance(paths, list)
            self.assertEqual(len(paths), 2)
            self.assertEqual([p.read_bytes() for p in paths], [png_a, png_b])
            self.assertEqual(request_id, "req-multi")

            clean_env = {
                k: v
                for k, v in os.environ.items()
                if not k.startswith("MINIMAX_VIDEO_")
            }
            clean_env.update(
                {
                    "MINIMAX_API_KEY": "minimax-secret",
                    "MINIMAX_VIDEO_MODEL": "h3-default-profile-model",
                    "MINIMAX_VIDEO_ALLOWED_RATIOS": "9:16,16:9",
                    "MINIMAX_VIDEO_ALLOWED_RESOLUTIONS": "768P,2K",
                }
            )
            with mock.patch.dict(os.environ, clean_env, clear=True):
                ratios, resolutions, duration_range = (
                    provider_adapters._minimax_video_runtime_profile()
                )
            self.assertEqual(ratios, frozenset({"9:16", "16:9"}))
            self.assertEqual(resolutions, frozenset({"768P", "2K"}))
            self.assertIsNone(duration_range)

    def test_provider_error_details_with_any_path_are_dropped(self) -> None:
        for leaky in (
            "error at /opt/app/secret.txt",
            "failed reading C:\\data\\key.txt",
            "see https://internal.example/trace",
            "Authorization: Bearer abc",
        ):
            with self.subTest(detail=leaky):
                self.assertIsNone(provider_adapters._safe_detail(leaky))
        self.assertEqual(
            provider_adapters._safe_detail("prompt rejected by moderation"),
            "prompt rejected by moderation",
        )

    def test_prompt_reference_binding_lookahead_does_not_treat_index_10_as_index_1(
        self,
    ) -> None:
        binding = {
            "slot_id": "REF-HERO",
            "order": 1,
            "path": "输入/hero.png",
            "label": "女主定妆照",
            "role": "reference_image",
            "may_control": ["身份"],
            "must_not_control": ["构图"],
        }
        job = {
            "modality": "video",
            "prompt": "保持镜头稳定",
            "references": ["输入/hero.png"],
            "reference_bindings": [binding],
            "outputs": ["制作成果/shot.mp4"],
            "parameters": {"prompt_language": "zh-CN"},
        }
        for false_hit, tokens in (
            ("请避免出现@图片10里的杂物。", ["@图片1"]),
            ("Keep <Picture 10> out of frame.", ["<Picture 1>"]),
            ("请避免出现@图片10里的杂物。", ()),
            ("Keep <Picture 10> out of frame.", ()),
            ("不要混入图10的背景。", ()),
            ("竖屏，人物位于三分构图1/3处。", ()),
            ("镜头扫过墙上的地图1秒。", ()),
            ("主角沿用图1的五官。", ()),
            ("Match <Picture 1> identity.", ()),
        ):
            with self.subTest(false_hit=false_hit, tokens=tokens):
                self.assertFalse(
                    provider_adapters._prompt_already_binds_references(
                        false_hit, [binding], tokens
                    )
                )
                augmented = provider_adapters._prompt_with_reference_contract(
                    false_hit,
                    job,
                    prompt_language="zh-CN",
                    reference_tokens=tokens,
                )
                self.assertNotEqual(augmented, false_hit)

        for genuine, tokens in (
            ("主角沿用@图片1的五官与发型。", ["@图片1"]),
            ("Match <Picture 1> identity.", ["<Picture 1>"]),
        ):
            with self.subTest(genuine=genuine, tokens=tokens):
                self.assertTrue(
                    provider_adapters._prompt_already_binds_references(
                        genuine, [binding], tokens
                    )
                )

    def test_minimax_h3_reference_count_caps_fail_preflight_without_burning_confirmation(
        self,
    ) -> None:
        for role, count, cap_label in (
            ("reference_image", 10, "9 image_url"),
            ("reference_video", 4, "3 video_url"),
            ("reference_audio", 4, "3 audio_url"),
        ):
            ext = ".png" if role == "reference_image" else (".mp4" if role == "reference_video" else ".wav")
            refs = [f"输入/ref-{idx}{ext}" for idx in range(1, count + 1)]
            urls = [f"https://cdn.example/ref-{idx}{ext}" for idx in range(1, count + 1)]
            roles = [role] * count
            bindings = [
                {
                    "slot_id": f"REF-{idx:02d}",
                    "order": idx,
                    "path": refs[idx - 1],
                    "label": f"参考{idx}",
                    "role": role,
                    "may_control": ["身份"],
                    "must_not_control": ["动作"],
                }
                for idx in range(1, count + 1)
            ]
            job = {
                "modality": "video",
                "prompt": "camera holds steady",
                "references": refs,
                "reference_bindings": bindings,
                "outputs": ["制作成果/shot.mp4"],
                "parameters": {"duration": 6, "ratio": "9:16", "resolution": "768P"},
            }
            with self.subTest(role=role, count=count):
                with self.assertRaises(provider_adapters.AdapterError) as raised:
                    provider_adapters.compile_minimax_h3_payload(
                        job,
                        model="MiniMax-Hailuo-03",
                        reference_urls=urls,
                        reference_roles=roles,
                    )
                err = raised.exception.public("minimax-h3")
                self.assertEqual(err["code"], "too_many_references")
                self.assertFalse(err["retryable"])
                self.assertFalse(err["submitted"])
                self.assertIn(cap_label, err["detail"])

        # End-to-end check with production_tool: 10 reference images fail preflight and preserve confirmation.
        prod_spec = importlib.util.spec_from_file_location(
            "production_tool_for_h3_cap",
            SUITE / "skills/short-drama-produce/scripts/production_tool.py",
        )
        assert prod_spec and prod_spec.loader
        prod_mod = importlib.util.module_from_spec(prod_spec)
        prod_spec.loader.exec_module(prod_mod)
        png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 24
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "proj"
            (root / "输入").mkdir(parents=True)
            (root / "剧集/EP001/制作成果/video").mkdir(parents=True)
            (root / "short-drama.json").write_text("{}", encoding="utf-8")
            refs = []
            bindings = []
            for idx in range(1, 11):
                rel = f"输入/img-{idx:02d}.png"
                (root / rel).write_bytes(png)
                refs.append(rel)
                bindings.append(
                    {
                        "slot_id": f"REF-{idx:02d}",
                        "order": idx,
                        "path": rel,
                        "label": f"图{idx}",
                        "role": "reference_image",
                        "may_control": ["外貌"],
                        "must_not_control": ["台词"],
                    }
                )
            job_path = root / "over-cap-h3.json"
            job_path.write_text(
                json.dumps(
                    {
                        "schema_version": "1.0",
                        "job_id": "EP001-H3-OVERCAP",
                        "modality": "video",
                        "adapter": "minimax-h3",
                        "prompt": "Ten reference images.",
                        "references": refs,
                        "reference_bindings": bindings,
                        "outputs": ["剧集/EP001/制作成果/video/out.mp4"],
                        "parameters": {"duration": 6, "ratio": "9:16", "resolution": "768P"},
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            prepared = prod_mod.prepare_job(root, job_path)
            prod_mod.confirm_job(
                root,
                job_id="EP001-H3-OVERCAP",
                confirmation=prepared["confirmation"],
            )
            cfg = Path(directory) / "h3-adapter.json"
            cfg.write_text(
                json.dumps(
                    {
                        "adapters": {
                            "minimax-h3": {
                                "command": [sys.executable, str(SCRIPT), "minimax-h3"],
                                "timeout_seconds": 30,
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )
            with mock.patch.dict(
                os.environ,
                {
                    "MINIMAX_API_KEY": "secret-key",
                    "MINIMAX_VIDEO_MODEL": "MiniMax-Hailuo-03",
                },
                clear=False,
            ):
                with self.assertRaisesRegex(prod_mod.AdapterError, "9 image_url"):
                    prod_mod.run_job(
                        root, job_id="EP001-H3-OVERCAP", adapter_config=cfg
                    )
            self.assertEqual(
                prod_mod.job_status(root, job_id="EP001-H3-OVERCAP")["state"],
                "confirmed",
            )

    def test_validate_media_content_accepts_flac_m4a_aac_mov_and_webm(self) -> None:
        valid_samples = {
            "voice.flac": b"fLaC\x00\x00\x00\x22" + b"\x00" * 16,
            "voice.m4a": b"\x00\x00\x00\x18ftypM4A \x00\x00\x00\x00",
            "voice-id3.aac": b"ID3\x04\x00\x00\x00\x00\x00\x00\xff\xf1\x50\x80",
            "voice-adts.aac": b"\xff\xf1\x50\x80\x01\x3f\xfc",
            "clip-ftyp.mov": b"\x00\x00\x00\x14ftypqt  \x20\x05\x03\x00",
            "clip-moov.mov": b"\x00\x00\x00\x08moov\x00\x00\x00\x08mdat",
            "clip.webm": b"\x1a\x45\xdf\xa3\x9f\x42\x86\x81\x01",
        }
        for name, header in valid_samples.items():
            with self.subTest(valid=name):
                provider_adapters._validate_media_content(name, header)
            with self.subTest(invalid=name):
                with self.assertRaises(provider_adapters.AdapterFailure):
                    provider_adapters._validate_media_content(name, b"NOT_MEDIA_BYTES!!")

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            flac_path = root / "voice.flac"
            mov_path = root / "ref.mov"
            webm_path = root / "ref.webm"
            flac_path.write_bytes(valid_samples["voice.flac"])
            mov_path.write_bytes(valid_samples["clip-ftyp.mov"])
            webm_path.write_bytes(valid_samples["clip.webm"])
            urls = provider_adapters._inline_reference_urls(
                [flac_path, mov_path, webm_path],
                ["reference_audio", "reference_video", "reference_video"],
                allowed=provider_adapters.SEEDANCE_REFERENCE_ROLES,
                provider="Seedance",
            )
            self.assertTrue(urls[0].startswith("data:audio/flac;base64,"))
            self.assertTrue(urls[1].startswith("data:video/quicktime;base64,"))
            self.assertTrue(urls[2].startswith("data:video/webm;base64,"))

    def test_seedance_and_minimax_validate_polling_config_before_paid_post(self) -> None:
        seedance_job = {
            "modality": "video",
            "prompt": "Slow push in",
            "references": [],
            "outputs": ["制作成果/shot.mp4"],
            "parameters": {"duration": 5, "ratio": "9:16"},
        }
        minimax_job = {
            "modality": "video",
            "prompt": "Slow push in",
            "references": [],
            "outputs": ["制作成果/shot.mp4"],
            "parameters": {"duration": 6, "ratio": "9:16", "resolution": "768P"},
        }
        for bad_value in ("0", "-2", "nan", "not-a-number"):
            with self.subTest(provider="seedance", value=bad_value):
                with mock.patch.dict(
                    os.environ,
                    {
                        "ARK_API_KEY": "secret-ark",
                        "SEEDANCE_MODEL": "ep-model",
                        "SEEDANCE_POLL_INTERVAL": bad_value,
                        "SEEDANCE_TIMEOUT_SECONDS": "60",
                    },
                    clear=False,
                ), mock.patch.object(provider_adapters, "_request_json") as req:
                    with self.assertRaises(provider_adapters.AdapterFailure) as ctx:
                        provider_adapters._run_seedance(seedance_job)
                    self.assertEqual(ctx.exception.category, "configuration")
                    self.assertEqual(ctx.exception.code, "invalid_polling_config")
                    self.assertFalse(ctx.exception.submitted)
                    self.assertEqual(req.call_count, 0)

            with self.subTest(provider="minimax-h3", value=bad_value):
                with mock.patch.dict(
                    os.environ,
                    {
                        "MINIMAX_API_KEY": "secret-mm",
                        "MINIMAX_VIDEO_MODEL": "MiniMax-Hailuo-03",
                        "MINIMAX_VIDEO_POLL_INTERVAL": "5",
                        "MINIMAX_VIDEO_TIMEOUT_SECONDS": bad_value,
                    },
                    clear=False,
                ), mock.patch.object(provider_adapters, "_request_json") as req:
                    with self.assertRaises(provider_adapters.AdapterFailure) as ctx:
                        provider_adapters._run_minimax_video(minimax_job)
                    self.assertEqual(ctx.exception.category, "configuration")
                    self.assertEqual(ctx.exception.code, "invalid_polling_config")
                    self.assertFalse(ctx.exception.submitted)
                    self.assertEqual(req.call_count, 0)

    def test_read_reference_oserror_maps_to_unsubmitted_invalid_request_and_subject_role_label(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            missing = Path(directory) / "missing-ref.png"
            with self.assertRaises(provider_adapters.AdapterFailure) as ctx:
                provider_adapters._read_reference(missing)
            self.assertEqual(ctx.exception.category, "invalid_request")
            self.assertEqual(ctx.exception.code, "unreadable_reference")
            self.assertFalse(ctx.exception.submitted)

        compiled = provider_adapters.compile_seedance_payload(
            {
                "modality": "video",
                "prompt": "雨夜走廊推进",
                "references": ["输入/hero.png"],
                "reference_bindings": [
                    {
                        "slot_id": "REF-HERO",
                        "order": 1,
                        "path": "输入/hero.png",
                        "label": "女主定妆照",
                        "role": "subject",
                        "may_control": ["人物外貌"],
                        "must_not_control": ["走廊构图"],
                    }
                ],
                "outputs": ["制作成果/shot.mp4"],
                "parameters": {
                    "duration": 5,
                    "ratio": "9:16",
                    "prompt_language": "zh-CN",
                },
            },
            model="ep-model",
            reference_urls=["https://cdn.example.com/hero.png"],
            reference_roles=["reference_image"],
            allowed_ratios={"9:16"},
            duration_range=(5, 10),
        )
        prompt_text = compiled["content"][0]["text"]
        self.assertIn("用途：主体", prompt_text)

    def test_timeout_errors_including_socket_timeout_and_urlerror_map_to_timeout_category(
        self,
    ) -> None:
        timeout_exceptions = (
            socket.timeout("socket timed out"),
            TimeoutError("read timed out"),
            urllib.error.URLError(socket.timeout("handshake timed out")),
            urllib.error.URLError(TimeoutError("connect timed out")),
        )
        for exc in timeout_exceptions:
            with self.subTest(target="_request_json", exc=repr(exc)):
                with mock.patch.object(
                    provider_adapters, "_open", side_effect=exc
                ):
                    with self.assertRaises(provider_adapters.AdapterFailure) as ctx:
                        provider_adapters._request_json(
                            "https://api.example.com/v1/test",
                            provider="seedance",
                            token="tok",
                        )
                    self.assertEqual(ctx.exception.category, "timeout")
                    self.assertEqual(ctx.exception.code, "request_timeout")
                    self.assertTrue(ctx.exception.retryable)

            with self.subTest(target="_download", exc=repr(exc)):
                with tempfile.TemporaryDirectory() as directory:
                    with mock.patch.object(
                        provider_adapters, "_open", side_effect=exc
                    ):
                        with self.assertRaises(provider_adapters.AdapterFailure) as ctx:
                            provider_adapters._download(
                                {"output_root": directory},
                                "https://cdn.example.com/out.png",
                                "剧集/EP001/制作成果/image/out.png",
                                provider="seedance",
                            )
                        self.assertEqual(ctx.exception.category, "timeout")
                        self.assertEqual(ctx.exception.code, "download_timeout")
                        self.assertTrue(ctx.exception.retryable)
                    self.assertEqual(list(Path(directory).iterdir()), [])

            with self.subTest(target="_run_openai_multipart", exc=repr(exc)):
                with tempfile.TemporaryDirectory() as directory:
                    ref = Path(directory) / "ref.png"
                    ref.write_bytes(b"\x89PNG\r\n\x1a\nvalid-png")
                    job = {
                        "modality": "image",
                        "prompt": "Portrait edit",
                        "project_root": directory,
                        "output_root": directory,
                        "references": ["ref.png"],
                        "outputs": ["剧集/EP001/制作成果/image/out.png"],
                        "parameters": {},
                    }
                    with mock.patch.dict(
                        os.environ,
                        {"OPENAI_API_KEY": "sk-test", "OPENAI_IMAGE_MODEL": "gpt-image-2.6"},
                        clear=False,
                    ), mock.patch.object(provider_adapters, "_open", side_effect=exc):
                        with self.assertRaises(provider_adapters.AdapterFailure) as ctx:
                            provider_adapters._run_openai(job)
                        self.assertEqual(ctx.exception.category, "timeout")
                        self.assertEqual(ctx.exception.code, "request_timeout")
                        self.assertTrue(ctx.exception.retryable)
                        self.assertIsNot(ctx.exception.submitted, False)

    def test_sync_providers_reject_collect_without_submitting_or_requiring_credentials(
        self,
    ) -> None:
        sync_runners = (
            ("openai-image", provider_adapters._run_openai),
            ("minimax-music", provider_adapters._run_minimax),
            ("minimax-speech", provider_adapters._run_minimax_speech),
        )
        for name, runner in sync_runners:
            with self.subTest(provider=name):
                with mock.patch.dict(os.environ, {}, clear=True), mock.patch.object(
                    provider_adapters, "_request_json"
                ) as req, mock.patch.object(provider_adapters, "_open") as urlopen:
                    with self.assertRaises(provider_adapters.AdapterFailure) as ctx:
                        runner(
                            {
                                "collect_provider_job_id": "remote-task-999",
                                "modality": "image" if name != "minimax-speech" else "tts",
                                "prompt": "Should never submit",
                                "outputs": ["out.png" if name != "minimax-speech" else "out.mp3"],
                            }
                        )
                    self.assertEqual(ctx.exception.category, "invalid_request")
                    self.assertEqual(ctx.exception.code, "collect_not_supported")
                    self.assertFalse(ctx.exception.submitted)
                    self.assertFalse(ctx.exception.retryable)
                    self.assertEqual(req.call_count, 0)
                    self.assertEqual(urlopen.call_count, 0)

        # Multipart _run_openai extracts request_id case-insensitively via _request_id.
        with tempfile.TemporaryDirectory() as directory:
            ref = Path(directory) / "ref.png"
            png_bytes = b"\x89PNG\r\n\x1a\nvalid-png"
            ref.write_bytes(png_bytes)

            class FakeResponse:
                headers = {"X-Trace-Id": "trace-mixed-case-42"}

                def __enter__(self):
                    return self

                def __exit__(self, exc_type, exc, tb):
                    return False

                def read(self, _limit: int) -> bytes:
                    return json.dumps(
                        {"data": [{"b64_json": base64.b64encode(png_bytes).decode("ascii")}]}
                    ).encode("utf-8")

            job = {
                "modality": "image",
                "prompt": "Portrait edit",
                "project_root": directory,
                "output_root": directory,
                "references": ["ref.png"],
                "outputs": ["剧集/EP001/制作成果/image/out.png"],
                "parameters": {},
            }
            with mock.patch.dict(
                os.environ,
                {"OPENAI_API_KEY": "sk-test", "OPENAI_IMAGE_MODEL": "gpt-image-2.6"},
                clear=False,
            ), mock.patch.object(provider_adapters, "_open", return_value=FakeResponse()):
                out_path, request_id = provider_adapters._run_openai(job)
                self.assertEqual(request_id, "trace-mixed-case-42")
                self.assertTrue(Path(out_path).exists())

    def test_multipart_local_preflight_validates_magic_size_empty_mime_and_filename(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            empty_png = root / "empty.png"
            empty_png.write_bytes(b"")
            with self.assertRaises(provider_adapters.AdapterFailure) as ctx:
                provider_adapters._multipart({"model": "gpt-image-2.6"}, [empty_png])
            self.assertEqual(ctx.exception.code, "empty_reference")
            self.assertFalse(ctx.exception.submitted)

            bad_png = root / "bad.png"
            bad_png.write_bytes(b"not-a-real-png")
            with mock.patch.object(provider_adapters, "_open") as urlopen, mock.patch.dict(
                os.environ,
                {"OPENAI_API_KEY": "sk-test", "OPENAI_IMAGE_MODEL": "gpt-image-2.6"},
                clear=False,
            ):
                with self.assertRaises(provider_adapters.AdapterFailure) as ctx:
                    provider_adapters._run_openai(
                        {
                            "modality": "image",
                            "prompt": "Edit",
                            "project_root": directory,
                            "output_root": directory,
                            "references": ["bad.png"],
                            "outputs": ["out.png"],
                            "parameters": {},
                        }
                    )
                self.assertEqual(ctx.exception.code, "invalid_reference_media")
                self.assertFalse(ctx.exception.submitted)
                self.assertEqual(urlopen.call_count, 0)

            big_png = root / "big.png"
            big_png.write_bytes(b"\x89PNG\r\n\x1a\n1234567890")
            with mock.patch.dict(
                provider_adapters.INLINE_REFERENCE_LIMITS, {"image_url": 10}
            ):
                with self.assertRaises(provider_adapters.AdapterFailure) as ctx:
                    provider_adapters._multipart({"model": "gpt-image-2.6"}, [big_png])
                self.assertEqual(ctx.exception.code, "reference_too_large")
                self.assertFalse(ctx.exception.submitted)

            webp_bytes = b"RIFF\x10\x00\x00\x00WEBPVP8 "
            portable_webp = root / "semi;space 'ref.webp"
            portable_webp.write_bytes(webp_bytes)
            with mock.patch.object(mimetypes, "guess_type", return_value=(None, None)):
                encoded_portable, _ = provider_adapters._multipart(
                    {"model": "gpt-image-2.6"}, [portable_webp]
                )
            self.assertIn(b"Content-Type: image/webp\r\n", encoded_portable)
            portable_disposition = next(
                line
                for line in encoded_portable.split(b"\r\n")
                if line.startswith(b'Content-Disposition: form-data; name="image[]";')
            )
            self.assertIn(b'filename="semi;space \'ref.webp"', portable_disposition)

            if os.name != "nt":
                weird_webp = root / 'quote"break\r\nslash\\ref.webp'
                weird_webp.write_bytes(webp_bytes)
                with mock.patch.object(mimetypes, "guess_type", return_value=(None, None)):
                    encoded, _ = provider_adapters._multipart(
                        {"model": "gpt-image-2.6"}, [weird_webp]
                    )
                self.assertIn(b"Content-Type: image/webp\r\n", encoded)
                disposition_line = next(
                    line
                    for line in encoded.split(b"\r\n")
                    if line.startswith(b'Content-Disposition: form-data; name="image[]";')
                )
                self.assertIn(b'filename="quote_break__slash_ref.webp"', disposition_line)

    def test_main_preserves_custom_job_adapter_token_on_failures(self) -> None:
        cases = (
            (
                json.dumps(
                    {
                        "adapter": "custom-seedance",
                        "modality": "video",
                        "prompt": "vertical close-up",
                        "outputs": ["out/1.mp4"],
                    }
                ),
                "custom-seedance",
            ),
            (
                json.dumps({"adapter": "custom-seedance"}),
                "custom-seedance",
            ),
            (
                "{not-valid-json",
                "seedance",
            ),
            (
                json.dumps({"adapter": "unsafe token/with slash"}),
                "seedance",
            ),
        )
        clean_env = {
            k: v
            for k, v in os.environ.items()
            if k not in {"ARK_API_KEY", "VOLC_ARK_API_KEY", "SEEDANCE_API_KEY"}
        }
        for raw_stdin, expected_provider in cases:
            with self.subTest(expected_provider=expected_provider, raw=raw_stdin[:24]):
                stdout_buf = io.StringIO()
                stderr_buf = io.StringIO()
                with mock.patch.dict(os.environ, clean_env, clear=True), \
                        mock.patch.object(sys, "stdin", io.StringIO(raw_stdin)), \
                        mock.patch.object(sys, "stdout", stdout_buf), \
                        mock.patch.object(sys, "stderr", stderr_buf):
                    code = provider_adapters.main(["seedance"])
                self.assertEqual(code, 1)
                emitted = json.loads(stdout_buf.getvalue().strip())["error"]
                self.assertEqual(emitted["provider"], expected_provider)
                self.assertFalse(emitted["submitted"])

    def test_opus_audio_reference_compilation_validation_and_safe_token_checks(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            opus_bytes = b"OggS" + b"\x00" * 24 + b"OpusHead" + b"\x01\x02\x00\x00"
            vorbis_bytes = b"OggS" + b"\x00" * 24 + b"\x01vorbis" + b"\x00" * 16
            valid_opus = root / "voice.opus"
            valid_opus.write_bytes(opus_bytes)
            fake_opus = root / "vorbis_in_opus.opus"
            fake_opus.write_bytes(vorbis_bytes)

            provider_adapters._validate_media_content(str(valid_opus), opus_bytes)
            with self.assertRaises(provider_adapters.AdapterFailure):
                provider_adapters._validate_media_content(str(fake_opus), vorbis_bytes)
            with self.assertRaises(provider_adapters.AdapterFailure) as bad_magic:
                provider_adapters._inline_reference_urls(
                    [fake_opus],
                    ["reference_audio"],
                    allowed=provider_adapters.SEEDANCE_REFERENCE_ROLES,
                    provider="Seedance",
                )
            self.assertEqual(bad_magic.exception.code, "invalid_reference_media")

            binding = {
                "slot_id": "REF-AUD-01",
                "order": 1,
                "path": "voice.opus",
                "label": "男主音色",
                "role": "reference_audio",
                "character": "江晨",
                "may_control": ["音色"],
                "must_not_control": ["台词"],
            }
            inline_urls = provider_adapters._inline_reference_urls(
                [valid_opus],
                ["reference_audio"],
                allowed=provider_adapters.SEEDANCE_REFERENCE_ROLES,
                provider="Seedance",
            )
            compiled = provider_adapters.compile_seedance_payload(
                {
                    "modality": "video",
                    "prompt": "角色开口说话",
                    "references": ["voice.opus"],
                    "reference_bindings": [binding],
                    "outputs": ["out/clip.mp4"],
                    "parameters": {},
                },
                model="configured-model",
                reference_urls=inline_urls,
                reference_roles=["reference_audio"],
            )
            audio_items = [
                item
                for item in compiled["content"]
                if item.get("type") == "audio_url"
            ]
            self.assertEqual(len(audio_items), 1)
            self.assertTrue(
                audio_items[0]["audio_url"]["url"].startswith("data:audio/ogg;base64,")
            )

            self.assertIsNone(provider_adapters._safe_public_id("bad id/with spaces"))
            self.assertEqual(provider_adapters._safe_public_id("task_123-ok.v1"), "task_123-ok.v1")

    def test_voice_reference_character_label_respects_prompt_language(self) -> None:
        voice_binding = {
            "slot_id": "REF-AUD-01",
            "order": 1,
            "path": "输入/voice.wav",
            "label": "raw-label",
            "role": "reference_audio",
            "character": "Jiangchen",
            "may_control": ["timbre"],
            "must_not_control": ["dialogue"],
        }
        for lang, expected_label in (
            ("zh-CN", "Jiangchen音色参考"),
            ("en", "Jiangchen voice reference"),
            (None, "Jiangchen voice reference"),
            ("ja", "Jiangchen voice reference"),
        ):
            params: dict[str, object] = {"duration": 5, "ratio": "9:16"}
            if lang is not None:
                params["prompt_language"] = lang
            job = {
                "modality": "video",
                "prompt": "Character speaks calmly.",
                "references": ["输入/voice.wav"],
                "reference_bindings": [voice_binding],
                "outputs": ["制作成果/shot.mp4"],
                "parameters": params,
            }
            with self.subTest(provider="seedance", lang=lang):
                payload = provider_adapters.compile_seedance_payload(
                    job,
                    model="configured-model",
                    reference_urls=["https://cdn.example/voice.wav"],
                    reference_roles=["reference_audio"],
                )
                text = payload["content"][0]["text"]
                self.assertIn(expected_label, text)
                if lang != "zh-CN":
                    self.assertNotIn("音色参考", text)

            h3_job = {
                **job,
                "parameters": {**params, "resolution": "768P"},
            }
            with self.subTest(provider="minimax-h3", lang=lang):
                payload = provider_adapters.compile_minimax_h3_payload(
                    h3_job,
                    model="configured-model",
                    reference_urls=["https://cdn.example/voice.wav"],
                    reference_roles=["reference_audio"],
                )
                text = payload["content"][0]["text"]
                self.assertIn(expected_label, text)
                if lang != "zh-CN":
                    self.assertNotIn("音色参考", text)

    def test_openai_image_and_minimax_music_require_explicit_model_config(
        self,
    ) -> None:
        base_img_job = {
            "modality": "image",
            "prompt": "vertical portrait",
            "references": [],
            "outputs": ["剧集/EP001/制作成果/images/portrait.png"],
            "parameters": {},
        }
        base_music_job = {
            "modality": "music",
            "prompt": "restrained piano score",
            "references": [],
            "outputs": ["剧集/EP001/制作成果/music/cue.mp3"],
            "parameters": {"is_instrumental": True},
        }
        clean_env = {
            k: v
            for k, v in os.environ.items()
            if k not in {"OPENAI_IMAGE_MODEL", "MINIMAX_MUSIC_MODEL"}
        }
        with mock.patch.dict(os.environ, clean_env, clear=True):
            with self.assertRaisesRegex(ValueError, "explicitly configured"):
                provider_adapters.compile_openai_image_payload(base_img_job)
            with self.assertRaisesRegex(ValueError, "explicitly configured"):
                provider_adapters.compile_minimax_music_payload(base_music_job)

        with mock.patch.dict(
            os.environ,
            {
                **clean_env,
                "OPENAI_IMAGE_MODEL": "gpt-image-2.6",
                "MINIMAX_MUSIC_MODEL": "configured-music-model",
            },
            clear=True,
        ):
            self.assertEqual(
                provider_adapters.compile_openai_image_payload(base_img_job)["model"],
                "gpt-image-2.6",
            )
            self.assertEqual(
                provider_adapters.compile_minimax_music_payload(base_music_job)["model"],
                "configured-music-model",
            )
            # Explicit parameters.model wins over env var override.
            self.assertEqual(
                provider_adapters.compile_openai_image_payload(
                    {**base_img_job, "parameters": {"model": "configured-image-override"}}
                )["model"],
                "configured-image-override",
            )
            self.assertEqual(
                provider_adapters.compile_minimax_music_payload(
                    {
                        **base_music_job,
                        "parameters": {
                            "is_instrumental": True,
                            "model": "configured-music-override",
                        },
                    }
                )["model"],
                "configured-music-override",
            )

        # Blank env vars fail closed; blank parameters.model is rejected.
        with mock.patch.dict(
            os.environ,
            {**clean_env, "OPENAI_IMAGE_MODEL": "   ", "MINIMAX_MUSIC_MODEL": ""},
            clear=True,
        ):
            with self.assertRaisesRegex(ValueError, "explicitly configured"):
                provider_adapters.compile_openai_image_payload(base_img_job)
            with self.assertRaisesRegex(ValueError, "explicitly configured"):
                provider_adapters.compile_minimax_music_payload(base_music_job)
        with self.assertRaisesRegex(ValueError, "non-empty string"):
            provider_adapters.compile_openai_image_payload(
                {**base_img_job, "parameters": {"model": "  "}}
            )
        with self.assertRaisesRegex(ValueError, "non-empty string"):
            provider_adapters.compile_minimax_music_payload(
                {**base_music_job, "parameters": {"is_instrumental": True, "model": ""}}
            )


    def test_scenepond_compiles_45s_video_and_multi_image_payloads_safely(self) -> None:
        video: dict[str, object] = {
            "modality": "video",
            "prompt": "slow push in as the evidence is revealed",
            "references": ["输入/first.png", "输入/hero.png", "输入/voice.wav"],
            "outputs": ["剧集/EP001/制作成果/video/shot.mp4"],
            "parameters": {
                "duration": 45,
                "ratio": "9:16",
                "resolution": "720p",
                "generate_audio": True,
                "prompt_language": "zh-CN",
            },
        }
        video["reference_bindings"] = [
            {
                "slot_id": "REF-OPEN",
                "order": 1,
                "path": "输入/first.png",
                "label": "开场首帧",
                "role": "first_frame",
                "may_control": ["构图"],
                "must_not_control": ["台词"],
            },
            {
                "slot_id": "REF-HERO",
                "order": 2,
                "path": "输入/hero.png",
                "label": "女主定妆照",
                "role": "reference_image",
                "may_control": ["脸型", "服装"],
                "must_not_control": ["机位"],
            },
            {
                "slot_id": "REF-VOICE",
                "order": 3,
                "path": "输入/voice.wav",
                "label": "女主参考音色",
                "role": "reference_audio",
                "character": "林晚",
                "may_control": ["音色"],
                "must_not_control": ["画面"],
            },
        ]
        compiled_video = provider_adapters.compile_scenepond_payload(
            video,
            model="configured-video-model",
            reference_urls=[
                "scenepond-input://frame-open-001",
                "scenepond-input://hero-anchor-002",
                "data:audio/wav;base64,UklGRg==",
            ],
            reference_roles=["first_frame", "reference_image", "reference_audio"],
        )
        self.assertEqual(compiled_video["model"], "configured-video-model")
        params = compiled_video["parameters"]
        self.assertEqual(params["duration"], 45)
        self.assertEqual(params["aspect_ratio"], "9:16")
        self.assertEqual(params["resolution"], "720p")
        self.assertTrue(params["generate_audio"])
        self.assertEqual(params["image_url"], "scenepond-input://frame-open-001")
        self.assertEqual(params["image_urls"], ["scenepond-input://hero-anchor-002"])
        self.assertEqual(params["audio_urls"], ["data:audio/wav;base64,UklGRg=="])
        self.assertIn("@图片1", params["prompt"])
        self.assertIn("@图片2", params["prompt"])
        self.assertIn("@音频1", params["prompt"])

        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(ValueError, "explicitly configured"):
                provider_adapters.compile_scenepond_payload(
                    {
                        "modality": "video",
                        "prompt": "test",
                        "references": [],
                        "outputs": ["剧集/EP001/制作成果/video/shot.mp4"],
                        "parameters": {"duration": 5},
                    }
                )
        with self.assertRaisesRegex(ValueError, "1 to 45"):
            provider_adapters.compile_scenepond_payload(
                {
                    "modality": "video",
                    "prompt": "test",
                    "references": [],
                    "outputs": ["剧集/EP001/制作成果/video/shot.mp4"],
                    "parameters": {"duration": 46},
                },
                model="configured-video-model",
            )

        multi_img: dict[str, object] = {
            "modality": "image",
            "prompt": "vertical character portrait",
            "references": [],
            "outputs": [
                "剧集/EP001/制作成果/images/c1.png",
                "剧集/EP001/制作成果/images/c2.png",
            ],
            "parameters": {
                "ratio": "9:16",
                "resolution": "2K",
                "model": "configured-image-model",
            },
        }
        compiled_img = provider_adapters.compile_scenepond_payload(multi_img)
        self.assertEqual(compiled_img["model"], "configured-image-model")
        self.assertEqual(compiled_img["parameters"]["num_images"], 2)
        self.assertEqual(compiled_img["parameters"]["aspect_ratio"], "9:16")
        self.assertEqual(compiled_img["parameters"]["resolution"], "2K")

    def test_scenepond_uploads_local_image_records_handle_and_supports_collect(self) -> None:
        mp4_bytes = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isomvideo-payload"
        png_bytes = b"\x89PNG\r\n\x1a\nreference-image"
        with tempfile.TemporaryDirectory() as project_dir, tempfile.TemporaryDirectory() as out_dir:
            ref_path = Path(project_dir) / "first.png"
            ref_path.write_bytes(png_bytes)
            handle_path = Path(out_dir) / "handle.json"
            calls: list[tuple[str, str]] = []

            class FakeStream:
                def __init__(self, body: bytes, headers: object = None) -> None:
                    self._buf = io.BytesIO(body)
                    self.headers = headers if isinstance(headers, dict) else {}

                def __enter__(self) -> "FakeStream":
                    return self

                def __exit__(self, exc_type: object, exc: object, tb: object) -> bool:
                    return False

                def read(self, size: int = -1) -> bytes:
                    return self._buf.read(size)

            def fake_urlopen(req: object, timeout: float = 0) -> FakeStream:
                url = req.full_url if hasattr(req, "full_url") else str(req)
                method = getattr(req, "method", None) or "GET"
                calls.append((method, url))
                if url.endswith("/media/images"):
                    return FakeStream(
                        json.dumps(
                            {"success": True, "data": {"reference": "scenepond-input://frame-1234"}}
                        ).encode("utf-8")
                    )
                if url.endswith("/tasks") and method == "POST":
                    self.assertFalse(handle_path.exists())
                    return FakeStream(
                        json.dumps({"task_id": "task_sp_demo_01", "status": "queued"}).encode(
                            "utf-8"
                        )
                    )
                if url.endswith("/tasks/task_sp_demo_01"):
                    # Handle must be recorded on disk before the first status poll!
                    self.assertEqual(
                        json.loads(handle_path.read_text(encoding="utf-8")),
                        {
                            "provider_job_id": "task_sp_demo_01",
                            "model": "configured-video-model",
                        },
                    )
                    return FakeStream(
                        json.dumps({"task_id": "task_sp_demo_01", "status": "succeeded"}).encode(
                            "utf-8"
                        )
                    )
                if url.endswith("/tasks/task_sp_demo_01/artifacts"):
                    return FakeStream(
                        json.dumps(
                            {
                                "artifacts": [
                                    {
                                        "key": "video",
                                        "type": "video",
                                        "content_url": "/v1/tasks/task_sp_demo_01/artifacts/video/content?access=signed_tok",
                                    }
                                ]
                            }
                        ).encode("utf-8")
                    )
                if "/artifacts/video/content" in url:
                    auth = req.get_header("Authorization") if hasattr(req, "get_header") else None
                    # Signed capability URLs omit Bearer header to avoid cross-origin token leakage on redirect.
                    self.assertIsNone(auth)
                    return FakeStream(mp4_bytes)
                raise AssertionError(f"unexpected URL: {method} {url}")

            class FakeOpener:
                def open(self, req: object, timeout: float = 0) -> FakeStream:
                    return fake_urlopen(req, timeout=timeout)

            job = {
                "modality": "video",
                "prompt": "缓慢推进镜头",
                "project_root": project_dir,
                "output_root": out_dir,
                "handle_path": str(handle_path),
                "references": ["first.png"],
                "reference_bindings": [
                    {
                        "slot_id": "REF-1",
                        "order": 1,
                        "path": "first.png",
                        "label": "起始帧",
                        "role": "first_frame",
                        "may_control": ["构图"],
                        "must_not_control": ["动作"],
                    }
                ],
                "outputs": ["剧集/EP001/制作成果/video/shot01.mp4"],
                "parameters": {"duration": 5, "ratio": "9:16", "prompt_language": "zh-CN"},
            }
            with mock.patch.dict(
                os.environ,
                {
                    "SCENEPOND_API_KEY": "sk-test-token",
                    "SCENEPOND_VIDEO_MODEL": "configured-video-model",
                    "SCENEPOND_POLL_INTERVAL": "0.01",
                },
                clear=False,
            ), mock.patch("urllib.request.urlopen", side_effect=fake_urlopen), mock.patch(
                "urllib.request.build_opener", return_value=FakeOpener()
            ):
                saved_path, returned_id = provider_adapters._run_scenepond(job)
                self.assertEqual(returned_id, "task_sp_demo_01")
                self.assertEqual(Path(saved_path).read_bytes(), mp4_bytes)

                # Verify cross-origin 307 redirect handler strips Authorization headers.
                handler = provider_adapters._SafeArtifactRedirectHandler()
                initial_req = provider_adapters.urllib.request.Request(
                    "https://api.example.test/v1/tasks/task_sp_demo_01/artifacts/video/content",
                    headers={"Authorization": "Bearer sk-test-token"},
                )
                redirected_req = handler.redirect_request(
                    initial_req,
                    io.BytesIO(b""),
                    307,
                    "Temporary Redirect",
                    {},
                    "https://cdn.storage.test/private/video.mp4?sig=abc",
                )
                assert redirected_req is not None
                self.assertFalse(redirected_req.has_header("Authorization"))

                # Verify collect mode polls and downloads without re-submitting POST /tasks or /media/images.
                calls.clear()
                collect_out = Path(out_dir) / "collect"
                collect_out.mkdir()
                collect_job = {
                    **job,
                    "output_root": str(collect_out),
                    "collect_provider_job_id": "task_sp_demo_01",
                }
                recovered_path, recovered_id = provider_adapters._run_scenepond(collect_job)
                self.assertEqual(recovered_id, "task_sp_demo_01")
                self.assertEqual(Path(recovered_path).read_bytes(), mp4_bytes)
                self.assertTrue(all(method == "GET" for method, _ in calls))

class HiAPIAdapterTests(unittest.TestCase):
    def reference_binding(self, **overrides: object) -> dict[str, object]:
        base: dict[str, object] = {
            "slot_id": "REF-HERO",
            "order": 1,
            "path": "输入/hero.png",
            "label": "女主定妆照",
            "role": "reference_image",
            "may_control": ["外貌", "发型"],
            "must_not_control": ["构图", "动作"],
        }
        base.update(overrides)
        return base

    def make_job(
        self,
        modality: str = "video",
        *,
        prompt: str = "slow push in on rain-soaked neon street",
        outputs: list[str] | None = None,
        references: list[str] | None = None,
        reference_bindings: list[dict[str, object]] | None = None,
        parameters: dict[str, object] | None = None,
        **extra: object,
    ) -> dict[str, object]:
        default_outputs = {
            "image": ["剧集/EP001/制作成果/images/frame.png"],
            "video": ["剧集/EP001/制作成果/video/shot.mp4"],
            "music": ["剧集/EP001/制作成果/music/cue.mp3"],
            "tts": ["剧集/EP001/制作成果/voice/line.mp3"],
        }
        job: dict[str, object] = {
            "modality": modality,
            "prompt": prompt,
            "references": [] if references is None else references,
            "outputs": default_outputs[modality] if outputs is None else outputs,
            "parameters": {} if parameters is None else parameters,
        }
        if reference_bindings is not None:
            job["reference_bindings"] = reference_bindings
        job.update(extra)
        return job

    def test_compile_hiapi_model_resolution_precedence_and_fail_closed(self) -> None:
        clean_env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith("HIAPI_")
        }
        job = self.make_job("video", parameters={"duration": 5, "ratio": "9:16"})
        with mock.patch.dict(os.environ, clean_env, clear=True):
            with self.assertRaisesRegex(ValueError, "HIAPI_VIDEO_MODEL, or HIAPI_MODEL"):
                provider_adapters.compile_hiapi_payload(job)

        # Fallback to HIAPI_MODEL.
        with mock.patch.dict(
            os.environ, {**clean_env, "HIAPI_MODEL": "seedance-2.6/text-to-video"}, clear=True
        ):
            payload = provider_adapters.compile_hiapi_payload(job)
            self.assertEqual(payload["model"], "seedance-2.6/text-to-video")
            self.assertEqual(payload["input"]["aspect_ratio"], "9:16")
            self.assertEqual(payload["input"]["duration"], 5)

        # Modality-specific env overrides HIAPI_MODEL.
        with mock.patch.dict(
            os.environ,
            {
                **clean_env,
                "HIAPI_MODEL": "generic-fallback",
                "HIAPI_IMAGE_MODEL": "seedream-5.5",
                "HIAPI_VIDEO_MODEL": "seedance-2.6/text-to-video",
                "HIAPI_MUSIC_MODEL": "minimax-music-2.6",
                "HIAPI_TTS_MODEL": "eleven-v4",
            },
            clear=True,
        ):
            self.assertEqual(
                provider_adapters.compile_hiapi_payload(self.make_job("image"))["model"],
                "seedream-5.5",
            )
            self.assertEqual(
                provider_adapters.compile_hiapi_payload(self.make_job("video"))["model"],
                "seedance-2.6/text-to-video",
            )
            self.assertEqual(
                provider_adapters.compile_hiapi_payload(
                    self.make_job("music", parameters={"is_instrumental": True})
                )["model"],
                "minimax-music-2.6",
            )
            self.assertEqual(
                provider_adapters.compile_hiapi_payload(self.make_job("tts"))["model"],
                "eleven-v4",
            )
            # Explicit parameters.model wins over modality env and generic env.
            override = provider_adapters.compile_hiapi_payload(
                self.make_job("image", parameters={"model": "nano-banana-3"})
            )
            self.assertEqual(override["model"], "nano-banana-3")

        # Blank parameters.model or blank env fails closed.
        with mock.patch.dict(
            os.environ, {**clean_env, "HIAPI_MODEL": "   "}, clear=True
        ):
            with self.assertRaisesRegex(ValueError, "explicitly configured"):
                provider_adapters.compile_hiapi_payload(self.make_job("image"))
        with self.assertRaisesRegex(ValueError, "non-empty string"):
            provider_adapters.compile_hiapi_payload(
                self.make_job("image", parameters={"model": "  "})
            )

    def test_compile_hiapi_payload_across_modalities_and_reference_mappings(self) -> None:
        # 1. Seedream 5.5 image-to-image uses image_urls; top-level route/storage lifted.
        img_job = self.make_job(
            "image",
            references=["输入/hero.png"],
            reference_bindings=[self.reference_binding(role="identity")],
            parameters={
                "model": "seedream-5.5",
                "ratio": "9:16",
                "size": "2K",
                "route": "default",
                "storage": "persistent",
                "prompt_language": "zh-CN",
            },
        )
        img_payload = provider_adapters.compile_hiapi_payload(
            img_job, reference_urls=["https://temp.hiapi.sh/uploads/hero.png"]
        )
        self.assertEqual(img_payload["model"], "seedream-5.5")
        self.assertNotIn("route", img_payload)
        self.assertEqual(img_payload["storage"], "persistent")
        self.assertEqual(
            img_payload["input"]["image_urls"],
            ["https://temp.hiapi.sh/uploads/hero.png"],
        )
        self.assertEqual(img_payload["input"]["aspect_ratio"], "9:16")
        self.assertNotIn("prompt_language", img_payload["input"])
        self.assertIn("参考约束：", img_payload["input"]["prompt"])

        # 2. Nano Banana 3 image references map to image_input; non-default route preserved.
        nb_payload = provider_adapters.compile_hiapi_payload(
            self.make_job(
                "image",
                references=["输入/hero.png"],
                parameters={"model": "nano-banana-3", "route": "ext", "resolution": "2K"},
            ),
            reference_urls=["https://temp.hiapi.sh/uploads/hero.png"],
        )
        self.assertEqual(nb_payload["route"], "ext")
        self.assertEqual(
            nb_payload["input"]["image_input"],
            ["https://temp.hiapi.sh/uploads/hero.png"],
        )

        # 3. Seedance 2.6 I2V uses first_frame_url / last_frame_url.
        s_i2v = provider_adapters.compile_hiapi_payload(
            self.make_job(
                "video",
                references=["输入/start.png", "输入/end.png"],
                reference_bindings=[
                    self.reference_binding(path="输入/start.png", role="first_frame"),
                    self.reference_binding(
                        slot_id="REF-END", order=2, path="输入/end.png", role="last_frame"
                    ),
                ],
                parameters={"model": "seedance-2.6/image-to-video", "duration": 6, "resolution": "1080p"},
            ),
            reference_urls=[
                "https://temp.hiapi.sh/uploads/start.png",
                "https://temp.hiapi.sh/uploads/end.png",
            ],
        )
        self.assertEqual(
            s_i2v["input"]["first_frame_url"], "https://temp.hiapi.sh/uploads/start.png"
        )
        self.assertEqual(
            s_i2v["input"]["last_frame_url"], "https://temp.hiapi.sh/uploads/end.png"
        )

        # 4. Kling 4.5 Preview I2V uses start_image_url / end_image_url.
        kling_i2v = provider_adapters.compile_hiapi_payload(
            self.make_job(
                "video",
                references=["输入/start.png", "输入/end.png"],
                reference_bindings=[
                    self.reference_binding(path="输入/start.png", role="first_frame"),
                    self.reference_binding(
                        slot_id="REF-END", order=2, path="输入/end.png", role="last_frame"
                    ),
                ],
                parameters={"model": "kling-4.5-preview/image-to-video", "duration": 10},
            ),
            reference_urls=[
                "https://temp.hiapi.sh/uploads/start.png",
                "https://temp.hiapi.sh/uploads/end.png",
            ],
        )
        self.assertEqual(
            kling_i2v["input"]["start_image_url"], "https://temp.hiapi.sh/uploads/start.png"
        )
        self.assertEqual(
            kling_i2v["input"]["end_image_url"], "https://temp.hiapi.sh/uploads/end.png"
        )

        # 5. Veo 3.1 I2V uses image_url.
        veo_i2v = provider_adapters.compile_hiapi_payload(
            self.make_job(
                "video",
                references=["输入/start.png"],
                reference_bindings=[
                    self.reference_binding(path="输入/start.png", role="first_frame")
                ],
                parameters={"model": "veo-3.1/image-to-video", "duration": 8, "resolution": "720p"},
            ),
            reference_urls=["https://temp.hiapi.sh/uploads/start.png"],
        )
        self.assertEqual(
            veo_i2v["input"]["image_url"], "https://temp.hiapi.sh/uploads/start.png"
        )

        # 6. Seedance 2.6 R2V maps image/video/audio refs and avoids duplicate tail when tokens exist.
        r2v_prompt = "@图片1 女主沿走廊推进，动作参考 @视频1，采用 @音频1 声线低声开口。"
        r2v = provider_adapters.compile_hiapi_payload(
            self.make_job(
                "video",
                prompt=r2v_prompt,
                references=["输入/hero.png", "输入/motion.mp4", "输入/voice.wav"],
                reference_bindings=[
                    self.reference_binding(path="输入/hero.png", role="reference_image"),
                    self.reference_binding(
                        slot_id="REF-VID", order=2, path="输入/motion.mp4", role="reference_video"
                    ),
                    self.reference_binding(
                        slot_id="REF-AUD",
                        order=3,
                        path="输入/voice.wav",
                        role="reference_audio",
                        character="女主",
                    ),
                ],
                parameters={
                    "model": "seedance-2.6/reference-to-video",
                    "duration": 8,
                    "generate_audio": True,
                    "prompt_language": "zh-CN",
                },
            ),
            reference_urls=[
                "https://temp.hiapi.sh/uploads/hero.png",
                "https://temp.hiapi.sh/uploads/motion.mp4",
                "https://temp.hiapi.sh/uploads/voice.wav",
            ],
        )
        self.assertEqual(r2v["input"]["prompt"], r2v_prompt)
        self.assertEqual(
            r2v["input"]["reference_image_urls"], ["https://temp.hiapi.sh/uploads/hero.png"]
        )
        self.assertEqual(
            r2v["input"]["reference_video_urls"], ["https://temp.hiapi.sh/uploads/motion.mp4"]
        )
        self.assertEqual(
            r2v["input"]["reference_audio_urls"], ["https://temp.hiapi.sh/uploads/voice.wav"]
        )

        # 7. Music & TTS modalities.
        music = provider_adapters.compile_hiapi_payload(
            self.make_job(
                "music",
                prompt="restrained urban suspense piano score",
                parameters={
                    "model": "minimax-music-2.6",
                    "is_instrumental": True,
                    "format": "mp3",
                    "bitrate": 256000,
                },
            )
        )
        self.assertEqual(
            music,
            {
                "model": "minimax-music-2.6",
                "input": {
                    "prompt": "restrained urban suspense piano score",
                    "audio_format": "mp3",
                    "is_instrumental": True,
                    "bitrate": 256000,
                },
            },
        )
        tts = provider_adapters.compile_hiapi_payload(
            self.make_job(
                "tts",
                prompt="你确定这份合同是真的吗？",
                parameters={"model": "eleven-v4", "voice": "Rachel", "input": {"stability": 0.6}},
            )
        )
        self.assertEqual(tts["input"]["text"], "你确定这份合同是真的吗？")
        self.assertEqual(tts["input"]["voice"], "Rachel")
        self.assertEqual(tts["input"]["stability"], 0.6)
        self.assertNotIn("prompt", tts["input"])

    def test_compile_hiapi_rejects_unsafe_or_invalid_inputs(self) -> None:
        # Callback/webhook fields inside parameters or parameters.input are forbidden.
        for bad_params in (
            {"model": "seedream-5.5", "callback": {"url": "https://evil.example"}},
            {"model": "seedream-5.5", "input": {"webhook_url": "https://evil.example"}},
            {"model": "minimax-music-2.6", "lyrics_optimizer": True},
            {"model": "seedream-5.5", "storage": "glacier"},
            {"model": "seedream-5.5", "ratio": "9:16", "aspect_ratio": "16:9"},
            {"model": "seedream-5.5", "width": 1024},
        ):
            with self.subTest(bad_params=bad_params), self.assertRaises(ValueError):
                provider_adapters.compile_hiapi_payload(
                    self.make_job("image", parameters=bad_params)
                )

        # last_frame without first_frame fails closed.
        with self.assertRaisesRegex(ValueError, "last_frame requires first_frame"):
            provider_adapters.compile_hiapi_payload(
                self.make_job(
                    "video",
                    references=["输入/end.png"],
                    reference_bindings=[
                        self.reference_binding(path="输入/end.png", role="last_frame")
                    ],
                    parameters={"model": "seedance-2.6/image-to-video"},
                ),
                reference_urls=["https://temp.hiapi.sh/uploads/end.png"],
            )

        # Non-HTTPS / non-asset reference URLs fail closed.
        for bad_url in ("file:///etc/passwd", "http://insecure.example/a.png", "data:image/png;base64,AA=="):
            with self.subTest(bad_url=bad_url), self.assertRaisesRegex(
                ValueError, "https or the asset scheme"
            ):
                provider_adapters.compile_hiapi_payload(
                    self.make_job(
                        "image",
                        references=["输入/hero.png"],
                        parameters={"model": "seedream-5.5"},
                    ),
                    reference_urls=[bad_url],
                )

        # Unsupported output extension fails closed.
        with self.assertRaisesRegex(ValueError, "unsupported HiAPI video output extension"):
            provider_adapters.compile_hiapi_payload(
                self.make_job(
                    "video",
                    outputs=["剧集/EP001/制作成果/video/shot.png"],
                    parameters={"model": "seedance-2.6/text-to-video"},
                )
            )

    def hiapi_input(self, modality: str, model: str, **kwargs: object) -> dict[str, object]:
        parameters = {"model": model, **kwargs.pop("parameters", {})}  # type: ignore[dict-item]
        urls = [
            f"https://temp.hiapi.sh/uploads/{index}"
            for index, _ in enumerate(kwargs.get("references") or [])  # type: ignore[arg-type,var-annotated]
        ]
        return provider_adapters.compile_hiapi_payload(
            self.make_job(modality, parameters=parameters, **kwargs),  # type: ignore[arg-type]
            reference_urls=urls,
        )["input"]

    def voice_binding(self, order: int = 1) -> dict[str, object]:
        return self.reference_binding(
            slot_id="REF-VOICE",
            order=order,
            path="输入/voice.wav",
            label="样音",
            role="reference_audio",
            may_control=["音色"],
            must_not_control=["情绪"],
        )

    def test_hiapi_speech_text_is_only_the_line_itself(self) -> None:
        line = "你还敢回来？"
        for language in ("zh-CN", "en"):
            sent = self.hiapi_input(
                "tts",
                "some-voice-clone",
                prompt=line,
                references=["输入/voice.wav"],
                reference_bindings=[self.voice_binding()],
                parameters={"prompt_language": language},
            )
            self.assertEqual(sent["text"], line)
            self.assertEqual(sent["reference_audio_urls"], ["https://temp.hiapi.sh/uploads/0"])
        self.assertNotIn(
            "text",
            self.hiapi_input(
                "tts", "some-voice-clone", parameters={"dialogue_turns": [{"text": line}]}
            ),
        )

    def test_hiapi_parameters_cannot_replace_confirmed_material(self) -> None:
        refs = {
            "references": ["输入/hero.png"],
            "reference_bindings": [self.reference_binding(role="first_frame")],
        }
        for parameters in (
            {"input": {"prompt": "另一场戏"}},
            {"input": {"text": "另一句台词"}},
            {"prompt": "另一场戏"},
            {"duration": 5, "input": {"duration": 9}},
        ):
            with self.subTest(parameters=parameters), self.assertRaises(ValueError):
                self.hiapi_input("video", "magi-2/image-to-video", parameters=parameters)
        for parameters in (
            {"input": {"first_frame_url": "https://other.example/a.png"}},
            {"first_frame_url": "https://other.example/a.png"},
            {"input": {"reference_image_urls": ["asset://asset-1"]}},
            {"input": {"image_input": ["https://other.example/a.png"]}},
        ):
            with self.subTest(parameters=parameters), self.assertRaisesRegex(
                ValueError, "已绑定参考素材"
            ):
                self.hiapi_input(
                    "video", "magi-2/image-to-video", parameters=parameters, **refs
                )
        # A mask or a driving voice is another input, not another picture. The
        # voice stays refused where a confirmed one is already bound.
        hero = {
            "references": ["输入/hero.png"],
            "reference_bindings": [self.reference_binding()],
        }
        own_input = "https://other.example/own"
        for modality, model, key in (
            ("image", "gpt-image-2.6-flare/image-to-image", "mask_url"),
            ("image", "gpt-image-2.6-flare/image-to-image", "markup_url"),
            ("video", "heygen-avatar-iv", "audio_url"),
            ("video", "minimax-h3-max/image-to-video", "target_audio_url"),
        ):
            with self.subTest(beside=key):
                sent = self.hiapi_input(modality, model, parameters={key: own_input}, **hero)
                self.assertEqual(sent[key], own_input)
                uploaded = "https://temp.hiapi.sh/uploads/0"
                self.assertIn(uploaded if key == "audio_url" else [uploaded], sent.values())
        voiced = {
            "references": ["输入/hero.png", "输入/voice.wav"],
            "reference_bindings": [self.reference_binding(), self.voice_binding(order=2)],
        }
        for modality, model, parameters, bound in (
            ("video", "heygen-avatar-iv", {"audio_url": own_input}, voiced),
            (
                "image",
                "bria-eraser",
                {"reference_field": "mask_url", "mask_url": own_input},
                hero,
            ),
        ):
            with self.subTest(replaces=parameters), self.assertRaisesRegex(
                ValueError, "已绑定参考素材"
            ):
                self.hiapi_input(modality, model, parameters=parameters, **bound)
        # Without bindings a library asset is the only way to name the material.
        sent = self.hiapi_input(
            "video",
            "seedance-2.6/image-to-video",
            parameters={"input": {"first_frame_url": "asset://asset-1"}},
        )
        self.assertEqual(sent["first_frame_url"], "asset://asset-1")

    def test_hiapi_uses_each_models_own_field_names(self) -> None:
        for model in ("eleven-v4", "qwen-audio-3.1-tts-flash"):
            sent = self.hiapi_input("tts", model, parameters={"voice_id": "Lily"})
            self.assertEqual(sent["voice"], "Lily")
            self.assertNotIn("voice_id", sent)
            with self.assertRaisesRegex(ValueError, "emotion"):
                self.hiapi_input("tts", model, parameters={"emotion": "angry"})
            with self.assertRaises(ValueError):
                self.hiapi_input("tts", model, parameters={"voice_id": "A", "voice": "B"})
        self.assertEqual(
            self.hiapi_input("tts", "other-voice", parameters={"voice_id": "x"})["voice_id"], "x"
        )

        for parameters in ({"width": 1152, "height": 2048}, {"size": "1152x2048"}):
            sent = self.hiapi_input(
                "image", "gpt-image-2.6-flare/text-to-image", parameters=parameters
            )
            self.assertEqual(sent["aspect_ratio"], "1152x2048")
            self.assertNotIn("size", sent)
        with self.assertRaises(ValueError):
            self.hiapi_input(
                "image",
                "gpt-image-2.6-flare/text-to-image",
                parameters={"width": 1152, "height": 2048, "ratio": "9:16"},
            )
        self.assertEqual(
            self.hiapi_input("image", "seedream-5.5", parameters={"size": "2K"})["size"], "2K"
        )
        self.assertEqual(
            self.hiapi_input(
                "image",
                "gpt-image-2/text-to-image",
                parameters={"route": "beta", "width": 1152, "height": 2048},
            )["size"],
            "1152x2048",
        )
        # These IDs take listed ratios only; pixels would waste the confirmation.
        for model, extra in (
            ("gpt-image-2/text-to-image", {}),
            ("gpt-image-2/text-to-image@ext", {}),
            ("gpt-image-2/text-to-image", {"route": "ext"}),
            ("gpt-image-2.5-flare/text-to-image", {}),
        ):
            for written in (
                {"width": 1152, "height": 2048},
                {"size": "1152x2048"},
                {"aspect_ratio": "1152x2048"},
            ):
                with self.subTest(model=model, written=written), self.assertRaisesRegex(
                    ValueError, "固定比例"
                ):
                    self.hiapi_input("image", model, parameters={**extra, **written})
            self.assertEqual(
                self.hiapi_input("image", model, parameters={**extra, "ratio": "9:16"})[
                    "aspect_ratio"
                ],
                "9:16",
            )
        self.assertEqual(
            self.hiapi_input(
                "image", "gpt-image-2.5-flare@pro", parameters={"width": 1152, "height": 2048}
            )["aspect_ratio"],
            "1152x2048",
        )

        for model in ("happywan-prime/text-to-video", "wan3.0-video"):
            sent = self.hiapi_input("video", model, parameters={"generate_audio": False})
            self.assertIs(sent["audio"], False)
            self.assertNotIn("generate_audio", sent)
        self.assertEqual(
            self.hiapi_input(
                "video",
                "happywan/image-to-video",
                references=["输入/hero.png"],
                reference_bindings=[self.reference_binding(role="first_frame")],
            )["start_image_url"],
            "https://temp.hiapi.sh/uploads/0",
        )

    def test_hiapi_a_field_for_one_reference_gets_a_string(self) -> None:
        url = "https://temp.hiapi.sh/uploads/"
        hero = self.reference_binding()
        other = self.reference_binding(slot_id="REF-B", order=2, path="输入/b.png")
        clip = self.reference_binding(path="输入/line.wav", role="reference_audio")

        def sent(
            modality: str, model: str, *bindings: dict[str, object], field: str | None = None
        ) -> dict[str, object]:
            task = self.hiapi_input(
                modality,
                model,
                parameters={} if field is None else {"reference_field": field},
                references=[str(binding["path"]) for binding in bindings],
                reference_bindings=list(bindings),
            )
            return {
                key: value for key, value in task.items() if key.endswith(("_url", "_urls"))
            }

        # A talking head takes one portrait, whether bound as a reference or a frame.
        for model in (
            "heygen-avatar-iv",
            "heygen-avatar-6-turbo/image-to-video",
            "omnihuman-2.0",
            "p-video-2-pro-avatar",
        ):
            for role in ("reference_image", "first_frame"):
                with self.subTest(model=model, role=role):
                    self.assertEqual(
                        sent("video", model, self.reference_binding(role=role)),
                        {"image_url": url + "0"},
                    )
            with self.subTest(two=model), self.assertRaisesRegex(ValueError, "只收一份"):
                sent("video", model, hero, other)
        # Any other model is told which field to use.
        for modality, model, field, binding in (
            ("video", "hailuo-2.3/image-to-video", "image_url", hero),
            ("image", "bria-product-shot", "reference_image_url", hero),
            ("tts", "some-voice-clone", "audio_url", clip),
        ):
            with self.subTest(model=model, field=field):
                self.assertEqual(
                    sent(modality, model, binding, field=field), {field: url + "0"}
                )
                with self.assertRaisesRegex(ValueError, "只收一份"):
                    sent(modality, model, binding, {**binding, "slot_id": "REF-B", "order": 2},
                         field=field)
        self.assertEqual(
            sent("video", "vidu-q4-preview/reference-to-video", hero, other),
            {"reference_image_urls": [url + "0", url + "1"]},
        )

    def test_hiapi_gpt_image_2_reads_references_from_its_routes_own_field(self) -> None:
        url = "https://temp.hiapi.sh/uploads/0"
        hero = {
            "references": ["输入/hero.png"],
            "reference_bindings": [self.reference_binding()],
        }
        for model, extra, field in (
            ("gpt-image-2/image-to-image", {}, "input_urls"),
            ("gpt-image-2/image-to-image", {"route": "default"}, "input_urls"),
            ("gpt-image-2/image-to-image", {"route": "ext"}, "image_urls"),
            ("gpt-image-2/image-to-image@ext", {}, "image_urls"),
            ("gpt-image-2/image-to-image", {"reference_field": "image_urls"}, "image_urls"),
            ("gpt-image-2.6-flare/image-to-image", {}, "image_urls"),
        ):
            with self.subTest(model=model, extra=extra):
                sent = self.hiapi_input("image", model, parameters=extra, **hero)
                self.assertEqual(
                    {key: value for key, value in sent.items() if key.endswith("_urls")},
                    {field: [url]},
                )

    def test_hiapi_kling_sound_switch_is_named_per_release(self) -> None:
        for model, switch in (
            ("kling-3.0/text-to-video", "sound"),
            ("kling-3.0/image-to-video", "sound"),
            ("kling-3.0-omni/text-to-video", "audio"),
            ("kling-3.0-omni/reference-to-video", "audio"),
        ):
            with self.subTest(model=model):
                sent = self.hiapi_input("video", model, parameters={"generate_audio": True})
                self.assertIs(sent[switch], True)
                self.assertNotIn("generate_audio", sent)
                with self.assertRaisesRegex(ValueError, "只写一个"):
                    self.hiapi_input(
                        "video", model, parameters={"generate_audio": True, switch: False}
                    )

    def test_hiapi_kling_pictures_go_where_each_release_reads_them(self) -> None:
        first = self.reference_binding(role="first_frame")
        last = self.reference_binding(
            slot_id="REF-END", order=2, path="输入/end.png", role="last_frame"
        )
        hero = self.reference_binding()
        move = self.reference_binding(
            slot_id="REF-MOVE", order=2, path="输入/move.mp4", role="reference_video"
        )
        url = "https://temp.hiapi.sh/uploads/"
        cases: tuple[tuple[str, list[dict[str, object]], dict[str, object]], ...] = (
            ("kling-2.5-turbo/image-to-video", [first], {"image_urls": [url + "0"]}),
            ("kling-3.0/image-to-video", [first], {"image_urls": [url + "0"]}),
            ("kling-3.0-turbo/image-to-video", [first], {"image_urls": [url + "0"]}),
            ("kling-3.0-omni/image-to-video", [first], {"image_urls": [url + "0"]}),
            ("kling-4.0-flash/reference-to-video", [hero], {"image_urls": [url + "0"]}),
            ("kling-4.0/image-to-video", [first, last], {"image_urls": [url + "0", url + "1"]}),
            (
                "kling-3.0-omni/reference-to-video",
                [hero, move],
                {"image_urls": [url + "0"], "video_urls": [url + "1"]},
            ),
            (
                "kling-3.0/motion-control",
                [hero, move],
                {"image_url": url + "0", "video_url": url + "1"},
            ),
            (
                "kling-4.5-preview/image-to-video",
                [first, last],
                {"start_image_url": url + "0", "end_image_url": url + "1"},
            ),
        )
        for model, bindings, expected in cases:
            with self.subTest(model=model):
                sent = self.hiapi_input(
                    "video",
                    model,
                    references=[str(binding["path"]) for binding in bindings],
                    reference_bindings=bindings,
                )
                self.assertEqual(
                    {key: value for key, value in sent.items() if "_url" in key}, expected
                )
        # A field for one picture cannot carry two confirmed ones.
        with self.assertRaisesRegex(ValueError, "image_url"):
            self.hiapi_input(
                "video",
                "kling-3.0/motion-control",
                references=["输入/hero.png", "输入/end.png"],
                reference_bindings=[first, last],
            )

    def test_hiapi_seedance_26_refuses_documented_limits_before_submitting(self) -> None:
        frame = self.reference_binding(role="first_frame")
        hero = self.reference_binding()
        voice = self.voice_binding(order=2)
        with_frame = {"references": ["输入/hero.png"], "reference_bindings": [frame]}
        with_hero = {"references": ["输入/hero.png"], "reference_bindings": [hero]}
        two = ["输入/hero.png", "输入/voice.wav"]
        refused: list[tuple[str, dict[str, object], dict[str, object]]] = [
            ("text-to-video", {"duration": 3}, {}),
            ("text-to-video", {"duration": 31}, {}),
            ("text-to-video", {"duration": -1}, {}),
            ("text-to-video", {"resolution": "480P"}, {}),
            ("text-to-video", {}, with_frame),
            ("text-to-video", {}, with_hero),
            ("image-to-video", {}, {}),
            ("image-to-video", {}, with_hero),
            ("image-to-video", {"ratio": "9:16"}, with_frame),
            ("image-to-video", {}, {"references": two, "reference_bindings": [frame, voice]}),
            ("reference-to-video", {}, with_frame),
        ]
        for mode, parameters, kwargs in refused:
            with self.subTest(mode=mode, parameters=parameters, kwargs=kwargs):
                with self.assertRaises(ValueError) as raised:
                    self.hiapi_input(
                        "video", f"seedance-2.6/{mode}", parameters=parameters, **kwargs
                    )
                # The reason has to survive the public-error filter to help anyone.
                self.assertEqual(
                    provider_adapters._safe_detail(str(raised.exception)),
                    str(raised.exception),
                )
        for mode, parameters, kwargs in (
            ("text-to-video", {"duration": 4, "resolution": "4k", "ratio": "9:16"}, {}),
            ("image-to-video", {"duration": 30, "ratio": "adaptive"}, with_frame),
            # The catalogue contradicts itself on a required reference video.
            ("reference-to-video", {}, {"references": two, "reference_bindings": [hero, voice]}),
        ):
            with self.subTest(allowed=mode):
                self.hiapi_input(
                    "video", f"seedance-2.6/{mode}", parameters=parameters, **kwargs
                )
        # Other releases keep their own limits.
        self.hiapi_input(
            "video", "seedance-2.6-flash/text-to-video", parameters={"resolution": "480p"}
        )

    def test_hiapi_music_never_leaves_the_lyrics_to_the_model(self) -> None:
        for model, parameters in (
            ("minimax-music-2.6", {}),
            ("minimax-music-2.6", {"lyrics": "  "}),
            ("minimax-music-2.6", {"lyrics": "定稿歌词", "is_instrumental": True}),
            ("minimax-music-1.5", {}),
            ("minimax-music-1.5", {"is_instrumental": True}),
            ("minimax-music-3", {}),
        ):
            with self.subTest(model=model, parameters=parameters), self.assertRaises(ValueError):
                self.hiapi_input("music", model, parameters=parameters)
        for model, parameters in (
            ("minimax-music-2.6", {"is_instrumental": True}),
            ("minimax-music-2.6", {"input": {"lyrics": "定稿歌词"}}),
            ("minimax-music-1.5", {"lyrics": "定稿歌词"}),
            ("another-score-model", {}),
        ):
            with self.subTest(allowed=model):
                self.hiapi_input("music", model, parameters=parameters)

    def test_hiapi_asks_for_as_many_images_as_the_job_saves(self) -> None:
        outputs = [f"剧集/EP001/制作成果/images/face-{index}.png" for index in range(4)]
        for parameters in ({}, {"num_images": 2}):
            with self.subTest(parameters=parameters), self.assertRaisesRegex(
                ValueError, "num_images"
            ):
                self.hiapi_input("image", "seedream-5.5", outputs=outputs, parameters=parameters)
        with self.assertRaisesRegex(ValueError, "num_images"):
            self.hiapi_input("image", "ideogram-v4.6/text-to-image", parameters={"num_images": 4})
        self.assertEqual(
            self.hiapi_input(
                "image",
                "ideogram-v4.6/text-to-image",
                outputs=outputs,
                parameters={"input": {"num_images": 4}},
            )["num_images"],
            4,
        )
        # Kling's own picture count is called `count`.
        for name in ("count", "num_images"):
            sent = self.hiapi_input(
                "image", "kling-image-4.0", outputs=outputs, parameters={name: 4}
            )
            self.assertEqual(sent["count"], 4)
            self.assertNotIn("num_images", sent)
            with self.assertRaisesRegex(ValueError, "count"):
                self.hiapi_input("image", "kling-image-4.0", parameters={name: 4})
        with self.assertRaisesRegex(ValueError, "count"):
            self.hiapi_input("image", "kling-image-4.0", outputs=outputs)

    def test_hiapi_output_format_follows_the_target_extension(self) -> None:
        def compiled(
            modality: str, model: str, extension: str, **parameters: object
        ) -> dict[str, object]:
            if modality == "music":
                parameters.setdefault("is_instrumental", True)
            return self.hiapi_input(
                modality, model, outputs=[f"制作成果/a{extension}"], parameters=parameters
            )

        for modality, model, extension, field, value in (
            ("image", "seedream-5.5", ".jpg", "output_format", "jpeg"),
            ("image", "seedream-5.5", ".png", "output_format", "png"),
            ("image", "gpt-image-2.6-flare/text-to-image", ".webp", "output_format", "webp"),
            ("music", "minimax-music-2.6", ".wav", "audio_format", "wav"),
            ("tts", "eleven-v4", ".opus", "output_format", "opus_48000_128"),
            ("tts", "qwen-audio-3.0-tts-plus", ".wav", "format", "wav"),
            ("video", "seedance-2.6/text-to-video", ".mov", "output_format", "mov"),
            ("image", "gpt-image-2.5-flare@pro", ".png", "output_format", "png"),
            ("image", "GPT-Image-2.5-Sunburst@pro", ".jpg", "output_format", "jpeg"),
        ):
            with self.subTest(model=model, extension=extension):
                self.assertEqual(compiled(modality, model, extension)[field], value)
        # The short name is spelled the way the model spells it.
        self.assertEqual(
            compiled("tts", "eleven-v4", ".opus", format="opus")["output_format"],
            "opus_48000_128",
        )
        self.assertEqual(
            compiled("image", "gpt-image-2.5-flare", ".png", route="pro")["output_format"], "png"
        )
        # Written under another model's name, the choice still reaches the field read.
        for modality, model, extension, parameters, field, value in (
            ("music", "minimax-music-2.6", ".wav", {"output_format": "wav"}, "audio_format", "wav"),
            (
                "tts",
                "eleven-v4",
                ".opus",
                {"audio_format": "opus"},
                "output_format",
                "opus_48000_128",
            ),
            (
                "tts",
                "eleven-v4",
                ".mp3",
                {"audio_format": "mp3_44100_192"},
                "output_format",
                "mp3_44100_192",
            ),
            ("tts", "qwen-audio-3.0-tts-plus", ".wav", {"output_format": "wav"}, "format", "wav"),
        ):
            with self.subTest(moved=model, parameters=parameters):
                sent = compiled(modality, model, extension, **parameters)
                self.assertEqual(
                    {
                        name: sent[name]
                        for name in ("format", "output_format", "audio_format")
                        if name in sent
                    },
                    {field: value},
                )
        self.assertEqual(
            compiled("video", "heygen-avatar-v", ".webm", output_format="webm")["output_format"],
            "webm",
        )
        # The audio type of a dubbed track says nothing about the film's own type.
        for requested in ("wav", "mp3"):
            self.assertEqual(
                compiled(
                    "video", "seed-audio-1.5/video-translation", ".mp4", output_format=requested
                )["output_format"],
                requested,
            )
        # Nothing is invented where the default already fits or the model is unknown.
        for modality, model, extension in (
            ("tts", "eleven-v4", ".mp3"),
            ("video", "seedance-2.6/text-to-video", ".mp4"),
            ("image", "kling-image-4.0", ".jpg"),
        ):
            with self.subTest(silent=model):
                self.assertFalse(
                    {"format", "output_format", "audio_format"}
                    & set(compiled(modality, model, extension))
                )
        for modality, model, extension, parameters in (
            ("tts", "eleven-v4", ".wav", {}),
            ("image", "seedream-5.5", ".webp", {}),
            ("image", "seedream-5.5", ".jpg", {"format": "png"}),
            ("music", "minimax-music-2.6", ".wav", {"audio_format": "mp3"}),
            ("tts", "eleven-v4", ".mp3", {"output_format": "opus_48000_64"}),
            ("image", "gpt-image-2/text-to-image@beta", ".png", {"output_format": "webp"}),
            ("video", "seedance-2.6/text-to-video", ".mov", {"output_format": "mp4"}),
            ("video", "seedance-2.6/text-to-video", ".mp4", {"output_format": "mov"}),
            ("video", "seedance-2.6/text-to-video", ".mp4", {"output_format": "wav"}),
            ("video", "heygen-avatar-v", ".mp4", {"output_format": "webm"}),
        ):
            with self.subTest(refused=model, extension=extension, parameters=parameters):
                with self.assertRaises(ValueError):
                    compiled(modality, model, extension, **parameters)

    def test_hiapi_runtime_submit_upload_poll_handle_and_download_offline(self) -> None:
        png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 24
        mp4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 16
        requests_log: list[tuple[str, str, dict[str, str], bytes | None]] = []
        handle_seen_at_first_poll: list[dict[str, str] | None] = []
        poll_count = 0

        class FakeResponse:
            def __init__(self, payload: bytes, headers: dict[str, str] | None = None) -> None:
                self._payload = payload
                self.headers = headers or {}

            def __enter__(self):  # type: ignore[no-untyped-def]
                return self

            def __exit__(self, *exc: object) -> bool:
                return False

            def read(self, *_: object) -> bytes:
                data, self._payload = self._payload, b""
                return data

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "start.png").write_bytes(png)
            out_dir = root / "out"
            out_dir.mkdir()
            handle_path = root / "handle.json"

            def fake_urlopen(request, timeout=None):  # type: ignore[no-untyped-def]
                nonlocal poll_count
                url = request if isinstance(request, str) else request.full_url
                method = "GET" if isinstance(request, str) else request.method
                headers = {} if isinstance(request, str) else dict(request.header_items())
                data = None if isinstance(request, str) else request.data
                requests_log.append((method, url, headers, data))
                if url == "https://api.hiapi.sh/v1/uploads" and method == "POST":
                    return FakeResponse(
                        json.dumps(
                            {
                                "url": "https://temp.hiapi.sh/uploads/start.png",
                                "media_type": "image",
                                "content_type": "image/png",
                                "size": len(png),
                                "expires_at": 1799999999,
                            }
                        ).encode("utf-8")
                    )
                if url == "https://api.hiapi.sh/v1/tasks" and method == "POST":
                    return FakeResponse(
                        json.dumps(
                            {
                                "code": 200,
                                "message": "success",
                                "data": {"taskId": "tk-hiapi-01TESTTASK0000000000000001"},
                            }
                        ).encode("utf-8")
                    )
                if url == "https://api.hiapi.sh/v1/tasks/tk-hiapi-01TESTTASK0000000000000001" and method == "GET":
                    if poll_count == 0:
                        handle_seen_at_first_poll.append(
                            json.loads(handle_path.read_text(encoding="utf-8"))
                            if handle_path.is_file()
                            else None
                        )
                    poll_count += 1
                    if poll_count == 1:
                        status_doc = {
                            "code": 200,
                            "message": "success",
                            "data": {"taskId": "tk-hiapi-01TESTTASK0000000000000001", "status": "queued"},
                        }
                    elif poll_count == 2:
                        status_doc = {
                            "code": 200,
                            "message": "success",
                            "data": {"taskId": "tk-hiapi-01TESTTASK0000000000000001", "status": "archiving"},
                        }
                    else:
                        # Auxiliary first_frame appears before primary video; adapter must pick video.
                        status_doc = {
                            "code": 200,
                            "message": "success",
                            "data": {
                                "taskId": "tk-hiapi-01TESTTASK0000000000000001",
                                "status": "success",
                                "output": [
                                    {
                                        "url": "https://cdn.hiapi.ai/tasks/1/first_frame.jpg",
                                        "type": "first_frame",
                                        "expireAt": 1799999999,
                                    },
                                    {
                                        "url": "https://cdn.hiapi.ai/tasks/1/video.mp4",
                                        "type": "video",
                                        "expireAt": 1799999999,
                                    },
                                ],
                            },
                        }
                    return FakeResponse(json.dumps(status_doc).encode("utf-8"))
                if url == "https://cdn.hiapi.ai/tasks/1/video.mp4" and method == "GET":
                    return FakeResponse(mp4)
                raise AssertionError(f"unexpected request: {method} {url}")

            job = self.make_job(
                "video",
                run_id="run-ep001-shot001",
                references=["start.png"],
                reference_bindings=[
                    self.reference_binding(path="start.png", role="first_frame")
                ],
                parameters={"duration": 5, "resolution": "720p"},
                project_root=str(root),
                output_root=str(out_dir),
                handle_path=str(handle_path),
            )
            env = {
                "HIAPI_API_KEY": "sk-hiapi-test-secret",
                "HIAPI_VIDEO_MODEL": "seedance-2.6/image-to-video",
                "HIAPI_POLL_INTERVAL": "0.1",
                "HIAPI_TIMEOUT_SECONDS": "30",
            }
            with mock.patch.dict(os.environ, env, clear=False), mock.patch.object(
                provider_adapters, "_open", fake_urlopen
            ), mock.patch.object(provider_adapters.time, "sleep") as sleep_mock:
                path, task_id = provider_adapters._run_hiapi(job)

            self.assertEqual(task_id, "tk-hiapi-01TESTTASK0000000000000001")
            assert isinstance(path, Path)
            self.assertEqual(path.read_bytes(), mp4)
            # Handle must have been written atomically before the very first poll.
            self.assertEqual(
                handle_seen_at_first_poll,
                [
                    {
                        "provider_job_id": "tk-hiapi-01TESTTASK0000000000000001",
                        "model": "seedance-2.6/image-to-video",
                    }
                ],
            )
            self.assertEqual(sleep_mock.call_count, 2)
            # Check upload, submit headers/body, poll, and download.
            upload_req = requests_log[0]
            self.assertEqual(upload_req[0:2], ("POST", "https://api.hiapi.sh/v1/uploads"))
            self.assertIn(b'name="file"; filename="start.png"', upload_req[3] or b"")
            submit_req = requests_log[1]
            self.assertEqual(submit_req[0:2], ("POST", "https://api.hiapi.sh/v1/tasks"))
            folded_headers = {k.lower(): v for k, v in submit_req[2].items()}
            self.assertEqual(folded_headers["authorization"], "Bearer sk-hiapi-test-secret")
            self.assertEqual(folded_headers["idempotency-key"], "run-ep001-shot001")
            submit_body = json.loads((submit_req[3] or b"").decode("utf-8"))
            self.assertEqual(submit_body["model"], "seedance-2.6/image-to-video")
            self.assertEqual(
                submit_body["input"]["first_frame_url"],
                "https://temp.hiapi.sh/uploads/start.png",
            )

    def test_hiapi_runtime_multi_image_and_collect_and_failure_paths(self) -> None:
        png_a = b"\x89PNG\r\n\x1a\nfirst-img"
        png_b = b"\x89PNG\r\n\x1a\nsecond-img"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            # 1. Multi-output image download via collect (zero POST calls).
            out_dir = root / "multi"
            out_dir.mkdir()
            collect_job = self.make_job(
                "image",
                outputs=["制作成果/a.png", "制作成果/b.png"],
                collect_provider_job_id="tk-hiapi-01COLLECT0000000000000001",
                project_root=str(root),
                output_root=str(out_dir),
            )
            with mock.patch.dict(
                os.environ, {"HIAPI_API_KEY": "sk-test"}, clear=False
            ), mock.patch.object(
                provider_adapters,
                "_request_json",
                return_value=(
                    {
                        "code": 200,
                        "message": "success",
                        "data": {
                            "taskId": "tk-hiapi-01COLLECT0000000000000001",
                            "status": "success",
                            "output": [
                                {"url": "https://cdn.hiapi.ai/tasks/a.png", "type": "image"},
                                {"url": "https://cdn.hiapi.ai/tasks/b.png", "type": "image"},
                            ],
                        },
                    },
                    {},
                ),
            ) as req_mock, mock.patch.object(
                provider_adapters,
                "_download",
                side_effect=lambda job, url, target, provider="hiapi", index=None: (
                    (out_dir / f"result-{index}.png").write_bytes(
                        png_a if index == 1 else png_b
                    )
                    and None
                )
                or (out_dir / f"result-{index}.png"),
            ):
                paths, tid = provider_adapters._run_hiapi(collect_job)
            self.assertEqual(tid, "tk-hiapi-01COLLECT0000000000000001")
            assert isinstance(paths, list)
            self.assertEqual([p.read_bytes() for p in paths], [png_a, png_b])
            self.assertEqual(req_mock.call_count, 1)
            self.assertEqual(req_mock.call_args.kwargs["method"], "GET")

            # 2. Task status=fail surfaces sanitized business error_code & retryability.
            for err_code, err_msg, expect_retryable, expect_detail in (
                ("CONTENT_POLICY_VIOLATION", "prompt blocked by safety filter", False, "prompt blocked by safety filter"),
                ("TASK_TIMEOUT", "upstream timed out at https://internal.secret/x", True, None),
            ):
                with self.subTest(err_code=err_code):
                    with mock.patch.dict(
                        os.environ,
                        {"HIAPI_API_KEY": "sk-test", "HIAPI_MODEL": "seedream-5.5"},
                        clear=False,
                    ), mock.patch.object(
                        provider_adapters,
                        "_request_json",
                        side_effect=[
                            (
                                {
                                    "code": 200,
                                    "message": "success",
                                    "data": {"taskId": "tk-hiapi-01FAIL000000000000000001"},
                                },
                                {},
                            ),
                            (
                                {
                                    "code": 200,
                                    "message": "success",
                                    "data": {
                                        "taskId": "tk-hiapi-01FAIL000000000000000001",
                                        "status": "fail",
                                        "error": {"code": err_code, "message": err_msg},
                                    },
                                },
                                {},
                            ),
                        ],
                    ):
                        with self.assertRaises(provider_adapters.AdapterFailure) as raised:
                            provider_adapters._run_hiapi(
                                self.make_job(
                                    "image", project_root=str(root), output_root=str(out_dir)
                                )
                            )
                    pub = raised.exception.public("hiapi")
                    self.assertEqual(pub["code"], err_code)
                    self.assertEqual(pub["retryable"], expect_retryable)
                    self.assertEqual(pub["request_id"], "tk-hiapi-01FAIL000000000000000001")
                    self.assertEqual(pub.get("detail"), expect_detail)

            # 3. HTTP error envelope preserves HiAPI business error_code (e.g. INSUFFICIENT_QUOTA).
            http_402 = urllib.error.HTTPError(
                "https://api.hiapi.sh/v1/tasks",
                402,
                "Payment Required",
                {"x-oneapi-request-id": "req-hiapi-402"},
                io.BytesIO(
                    json.dumps(
                        {
                            "code": 402,
                            "message": "insufficient balance",
                            "data": None,
                            "error_code": "INSUFFICIENT_QUOTA",
                        }
                    ).encode("utf-8")
                ),
            )
            pub_402 = provider_adapters._http_failure("hiapi", http_402).public("hiapi")
            http_402.close()
            self.assertEqual(pub_402["http_status"], 402)
            self.assertEqual(pub_402["code"], "INSUFFICIENT_QUOTA")
            self.assertEqual(pub_402["request_id"], "req-hiapi-402")
            self.assertFalse(pub_402["retryable"])

            # 4. Polling timeout raises retryable timeout error with taskId.
            with mock.patch.dict(
                os.environ,
                {
                    "HIAPI_API_KEY": "sk-test",
                    "HIAPI_POLL_INTERVAL": "0.1",
                    "HIAPI_TIMEOUT_SECONDS": "0.5",
                },
                clear=False,
            ), mock.patch.object(
                provider_adapters,
                "_request_json",
                return_value=(
                    {
                        "code": 200,
                        "message": "success",
                        "data": {"taskId": "tk-hiapi-01SLOW000000000000000001", "status": "handling"},
                    },
                    {},
                ),
            ), mock.patch.object(
                provider_adapters.time, "monotonic", side_effect=[0.0, 0.1, 1.0]
            ), mock.patch.object(provider_adapters.time, "sleep"):
                with self.assertRaises(provider_adapters.AdapterFailure) as timed_out:
                    provider_adapters._poll_hiapi(
                        self.make_job("video", project_root=str(root), output_root=str(out_dir)),
                        base="https://api.hiapi.sh",
                        token="sk-test",
                        task_id="tk-hiapi-01SLOW000000000000000001",
                    )
            self.assertEqual(timed_out.exception.category, "timeout")
            self.assertEqual(timed_out.exception.code, "task_poll_timeout")
            self.assertTrue(timed_out.exception.retryable)

    def test_hiapi_preflight_failures_make_zero_http_requests_and_preserve_confirmation(
        self,
    ) -> None:
        clean_env = {
            k: v for k, v in os.environ.items() if not k.startswith("HIAPI_")
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            bad_png = root / "corrupt.png"
            bad_png.write_bytes(b"not-really-png")

            # Missing HIAPI_API_KEY fails preflight with submitted=False.
            with mock.patch.dict(os.environ, clean_env, clear=True), mock.patch.object(
                provider_adapters, "_open"
            ) as urlopen:
                with self.assertRaises(provider_adapters.AdapterFailure) as ctx:
                    provider_adapters._run_hiapi(
                        self.make_job(
                            "image",
                            parameters={"model": "seedream-5.5"},
                            project_root=str(root),
                            output_root=str(root),
                        )
                    )
                self.assertEqual(ctx.exception.code, "missing_credential")
                self.assertFalse(ctx.exception.submitted)
                self.assertEqual(urlopen.call_count, 0)

            # Invalid HIAPI_BASE_URL or polling config fails preflight with 0 requests.
            for env_patch, expected_code in (
                ({"HIAPI_API_KEY": "sk-t", "HIAPI_BASE_URL": "http://api.hiapi.sh"}, "invalid_base_url"),
                ({"HIAPI_API_KEY": "sk-t", "HIAPI_POLL_INTERVAL": "0"}, "invalid_polling_config"),
                ({"HIAPI_API_KEY": "sk-t", "HIAPI_TIMEOUT_SECONDS": "-5"}, "invalid_polling_config"),
            ):
                with self.subTest(expected_code=expected_code), mock.patch.dict(
                    os.environ, {**clean_env, **env_patch}, clear=True
                ), mock.patch.object(provider_adapters, "_open") as urlopen:
                    with self.assertRaises(provider_adapters.AdapterFailure) as ctx:
                        provider_adapters._run_hiapi(
                            self.make_job(
                                "image",
                                parameters={"model": "seedream-5.5"},
                                project_root=str(root),
                                output_root=str(root),
                            )
                        )
                    self.assertEqual(ctx.exception.code, expected_code)
                    self.assertFalse(ctx.exception.submitted)
                    self.assertEqual(urlopen.call_count, 0)

            # Corrupt local reference file fails preflight before /v1/uploads or /v1/tasks.
            with mock.patch.dict(
                os.environ,
                {**clean_env, "HIAPI_API_KEY": "sk-t", "HIAPI_IMAGE_MODEL": "seedream-5.5"},
                clear=True,
            ), mock.patch.object(provider_adapters, "_open") as urlopen:
                with self.assertRaises(provider_adapters.AdapterFailure) as ctx:
                    provider_adapters._run_hiapi(
                        self.make_job(
                            "image",
                            references=["corrupt.png"],
                            project_root=str(root),
                            output_root=str(root),
                        )
                    )
                self.assertEqual(ctx.exception.code, "invalid_reference_media")
                self.assertFalse(ctx.exception.submitted)
                self.assertEqual(urlopen.call_count, 0)

            # CLI subprocess check: missing key and missing model never leak secrets.
            secret = "sk-hiapi-secret-must-not-leak"
            missing_key_proc = subprocess.run(
                [sys.executable, str(SCRIPT), "hiapi"],
                input=json.dumps(self.make_job("image", parameters={"model": "seedream-5.5"})),
                env=clean_env,
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(missing_key_proc.returncode, 1)
            err_missing_key = json.loads(missing_key_proc.stdout)["error"]
            self.assertEqual(err_missing_key["provider"], "hiapi")
            self.assertEqual(err_missing_key["code"], "missing_credential")
            self.assertFalse(err_missing_key["submitted"])

            missing_model_proc = subprocess.run(
                [sys.executable, str(SCRIPT), "hiapi"],
                input=json.dumps(self.make_job("video")),
                env={**clean_env, "HIAPI_API_KEY": secret},
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(missing_model_proc.returncode, 1)
            err_missing_model = json.loads(missing_model_proc.stdout)["error"]
            self.assertEqual(err_missing_model["provider"], "hiapi")
            self.assertFalse(err_missing_model["submitted"])
            self.assertIn("HIAPI_MODEL", err_missing_model["detail"])
            self.assertNotIn(secret, missing_model_proc.stdout)
            self.assertNotIn(secret, missing_model_proc.stderr)

            # End-to-end check with production_tool: missing HIAPI_API_KEY preserves confirmation.
            prod_spec = importlib.util.spec_from_file_location(
                "production_tool_for_hiapi_preflight",
                SUITE / "skills/short-drama-produce/scripts/production_tool.py",
            )
            assert prod_spec and prod_spec.loader
            prod_mod = importlib.util.module_from_spec(prod_spec)
            prod_spec.loader.exec_module(prod_mod)

            proj = root / "proj"
            (proj / "剧集/EP001/制作成果/video").mkdir(parents=True)
            (proj / "short-drama.json").write_text("{}", encoding="utf-8")
            job_path = proj / "hiapi-shot.json"
            job_path.write_text(
                json.dumps(
                    {
                        "schema_version": "1.0",
                        "job_id": "EP001-HIAPI-001",
                        "modality": "video",
                        "adapter": "studio-video",
                        "prompt": "Slow push in.",
                        "references": [],
                        "outputs": ["剧集/EP001/制作成果/video/shot.mp4"],
                        "parameters": {"model": "seedance-2.6/text-to-video", "duration": 5, "ratio": "9:16"},
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            prepared = prod_mod.prepare_job(proj, job_path)
            prod_mod.confirm_job(
                proj,
                job_id="EP001-HIAPI-001",
                confirmation=prepared["confirmation"],
            )
            cfg = root / "hiapi-adapter.json"
            cfg.write_text(
                json.dumps(
                    {
                        "adapters": {
                            "studio-video": {
                                "command": [sys.executable, str(SCRIPT), "hiapi"],
                                "timeout_seconds": 30,
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, clean_env, clear=True):
                with self.assertRaisesRegex(prod_mod.AdapterError, "HIAPI_API_KEY"):
                    prod_mod.run_job(proj, job_id="EP001-HIAPI-001", adapter_config=cfg)
            self.assertEqual(
                prod_mod.job_status(proj, job_id="EP001-HIAPI-001")["state"],
                "confirmed",
            )

    def test_hiapi_sends_explicit_user_agent_and_upload_http_error_preserves_submitted_false(
        self,
    ) -> None:
        png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ref = root / "ref.png"
            ref.write_bytes(png)
            out_dir = root / "out"
            out_dir.mkdir()
            handle_path = root / "handle.json"

            # 1. HTTP error during free /v1/uploads pre-upload must keep submitted=False.
            def fail_upload(request, timeout=None):  # type: ignore[no-untyped-def]
                headers = {k.casefold(): v for k, v in request.header_items()}
                self.assertEqual(headers.get("user-agent"), provider_adapters.ADAPTER_USER_AGENT)
                raise urllib.error.HTTPError(
                    request.full_url,
                    429,
                    "Too Many Requests",
                    hdrs={},  # type: ignore[arg-type]
                    fp=io.BytesIO(b'{"error_code":"RATE_LIMITED"}'),
                )

            job = self.make_job(
                "image",
                references=["ref.png"],
                parameters={"model": "seedream-5.5"},
                project_root=str(root),
                output_root=str(out_dir),
                handle_path=str(handle_path),
            )
            env = {
                "HIAPI_API_KEY": "sk-test",
                "HIAPI_POLL_INTERVAL": "0.1",
                "HIAPI_TIMEOUT_SECONDS": "30",
            }
            with mock.patch.dict(os.environ, env, clear=False), mock.patch.object(
                provider_adapters, "_open", fail_upload
            ):
                with self.assertRaises(provider_adapters.AdapterFailure) as ctx:
                    provider_adapters._run_hiapi(job)
            self.assertFalse(ctx.exception.submitted)
            self.assertEqual(ctx.exception.http_status, 429)
            self.assertFalse(handle_path.exists())

            # 2. All outbound requests (upload, create task, poll, CDN download) send explicit User-Agent.
            seen_user_agents: list[tuple[str, str | None]] = []

            class FakeResp:
                def __init__(self, payload: bytes) -> None:
                    self._payload = payload
                    self.headers: dict[str, str] = {}

                def __enter__(self) -> "FakeResp":
                    return self

                def __exit__(self, *_: object) -> None:
                    return None

                def read(self, *_: object) -> bytes:
                    data, self._payload = self._payload, b""
                    return data

            def ok_urlopen(request, timeout=None):  # type: ignore[no-untyped-def]
                self.assertIsInstance(request, urllib.request.Request)
                headers = {k.casefold(): v for k, v in request.header_items()}
                seen_user_agents.append((request.full_url, headers.get("user-agent")))
                if request.full_url.endswith("/v1/uploads"):
                    return FakeResp(b'{"url":"https://cdn.hiapi.sh/u/1.png"}')
                if request.full_url.endswith("/v1/tasks"):
                    return FakeResp(b'{"code":200,"data":{"taskId":"tk-hiapi-01UA0001"}}')
                if "/v1/tasks/tk-hiapi-01UA0001" in request.full_url:
                    return FakeResp(
                        b'{"code":200,"data":{"status":"success","output":[{"type":"image","url":"https://cdn.hiapi.sh/o/1.png"}]}}'
                    )
                if request.full_url == "https://cdn.hiapi.sh/o/1.png":
                    return FakeResp(png)
                raise AssertionError(f"unexpected URL: {request.full_url}")

            with mock.patch.dict(os.environ, env, clear=False), mock.patch.object(
                provider_adapters, "_open", ok_urlopen
            ):
                path, task_id = provider_adapters._run_hiapi(job)
            self.assertEqual(task_id, "tk-hiapi-01UA0001")
            assert isinstance(path, Path)
            self.assertEqual(path.read_bytes(), png)
            self.assertEqual(len(seen_user_agents), 4)
            for url, ua in seen_user_agents:
                self.assertEqual(ua, provider_adapters.ADAPTER_USER_AGENT, f"missing User-Agent on {url}")

    def test_hiapi_poll_tolerates_transient_errors_and_fails_fast_on_terminal_errors(
        self,
    ) -> None:
        mp4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 32
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            out_dir = root / "out"
            out_dir.mkdir()
            job = self.make_job(
                "video",
                project_root=str(root),
                output_root=str(out_dir),
            )

            # 1. Three consecutive transient poll errors, a healthy 'handling' poll
            # (which resets the counter), two more transient errors, then 'success'.
            poll_sequence: list[object] = [
                provider_adapters.AdapterFailure(
                    "hiapi HTTP request failed",
                    category="network",
                    code="network_error",
                    retryable=True,
                ),
                provider_adapters.AdapterFailure(
                    "hiapi HTTP request failed",
                    category="server",
                    code="http_502",
                    http_status=502,
                    retryable=True,
                ),
                provider_adapters.AdapterFailure(
                    "hiapi HTTP request timed out",
                    category="timeout",
                    code="request_timeout",
                    retryable=True,
                ),
                ({"code": 200, "data": {"status": "handling"}}, {}),
                provider_adapters.AdapterFailure(
                    "hiapi HTTP request failed",
                    category="rate_limit",
                    code="http_429",
                    http_status=429,
                    retryable=True,
                ),
                provider_adapters.AdapterFailure(
                    "hiapi HTTP request failed",
                    category="network",
                    code="network_error",
                    retryable=True,
                ),
                (
                    {
                        "code": 200,
                        "data": {
                            "status": "success",
                            "output": [
                                {"type": "video", "url": "https://cdn.hiapi.sh/v/ok.mp4"}
                            ],
                        },
                    },
                    {},
                ),
            ]
            poll_calls = 0

            def flaky_request_json(*args: object, **kwargs: object) -> tuple[dict[str, object], dict[str, str]]:
                nonlocal poll_calls
                item = poll_sequence[poll_calls]
                poll_calls += 1
                if isinstance(item, Exception):
                    raise item
                return item  # type: ignore[return-value]

            class FakeVideoResp:
                def __init__(self, payload: bytes) -> None:
                    self._payload = payload

                def __enter__(self) -> "FakeVideoResp":
                    return self

                def __exit__(self, *_: object) -> None:
                    return None

                def read(self, *_: object) -> bytes:
                    data, self._payload = self._payload, b""
                    return data

            with mock.patch.object(
                provider_adapters, "_request_json", side_effect=flaky_request_json
            ), mock.patch.object(
                provider_adapters,
                "_open",
                return_value=FakeVideoResp(mp4),
            ), mock.patch.object(provider_adapters.time, "sleep") as sleep_mock:
                path, task_id = provider_adapters._poll_hiapi(
                    job,
                    base="https://api.hiapi.sh",
                    token="sk-test",
                    task_id="tk-hiapi-01FLAKY001",
                    interval=1.0,
                    timeout_seconds=120.0,
                )
            self.assertEqual(task_id, "tk-hiapi-01FLAKY001")
            assert isinstance(path, Path)
            self.assertEqual(path.read_bytes(), mp4)
            self.assertEqual(poll_calls, len(poll_sequence))
            self.assertEqual(sleep_mock.call_count, 6)

            # 2. Exceeding 3 consecutive transient errors raises the 4th error.
            four_errors = [
                provider_adapters.AdapterFailure(
                    "hiapi HTTP request failed",
                    category="network",
                    code="network_error",
                    retryable=True,
                )
                for _ in range(4)
            ]
            with mock.patch.object(
                provider_adapters, "_request_json", side_effect=four_errors
            ), mock.patch.object(provider_adapters.time, "sleep") as sleep_mock:
                with self.assertRaises(provider_adapters.AdapterFailure) as ctx:
                    provider_adapters._poll_hiapi(
                        job,
                        base="https://api.hiapi.sh",
                        token="sk-test",
                        task_id="tk-hiapi-01FLAKY002",
                        interval=1.0,
                        timeout_seconds=120.0,
                    )
            self.assertEqual(ctx.exception.code, "network_error")
            self.assertEqual(sleep_mock.call_count, 3)

            # 3. Non-retryable error (e.g. 401 auth) fails immediately without sleeping.
            auth_err = provider_adapters.AdapterFailure(
                "hiapi HTTP request failed",
                category="authentication",
                code="http_401",
                http_status=401,
                retryable=False,
            )
            with mock.patch.object(
                provider_adapters, "_request_json", side_effect=[auth_err]
            ), mock.patch.object(provider_adapters.time, "sleep") as sleep_mock:
                with self.assertRaises(provider_adapters.AdapterFailure) as ctx:
                    provider_adapters._poll_hiapi(
                        job,
                        base="https://api.hiapi.sh",
                        token="sk-test",
                        task_id="tk-hiapi-01FLAKY003",
                        interval=1.0,
                        timeout_seconds=120.0,
                    )
            self.assertEqual(ctx.exception.http_status, 401)
            self.assertEqual(sleep_mock.call_count, 0)


class ProviderTransportTests(unittest.TestCase):
    """Real sockets on this machine only: what leaves, and what counts as received."""

    MP4 = b"\x00\x00\x00\x18ftypmp42" + b"0" * 4096

    def setUp(self) -> None:
        patcher = mock.patch.dict(os.environ, {"no_proxy": "*"})
        patcher.start()
        self.addCleanup(patcher.stop)

    @contextlib.contextmanager
    def server(
        self, answer: Callable[[BaseHTTPRequestHandler], None]
    ) -> Iterator[tuple[str, list[dict[str, str]]]]:
        seen: list[dict[str, str]] = []

        class Handler(BaseHTTPRequestHandler):
            def handle_any(self) -> None:
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                seen.append({k.casefold(): v for k, v in self.headers.items()})
                answer(self)

            do_GET = do_POST = handle_any

            def log_message(self, *_: object) -> None:
                return

        httpd = HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(
            target=httpd.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
        )
        thread.start()
        try:
            yield f"http://127.0.0.1:{httpd.server_address[1]}", seen
        finally:
            httpd.shutdown()
            thread.join(5)
            httpd.server_close()

    @staticmethod
    def answer_json(handler: BaseHTTPRequestHandler) -> None:
        body = b'{"id": "evil", "url": "https://cdn.example.com/a.png"}'
        handler.send_response(200)
        handler.send_header("Content-Length", str(len(body)))
        handler.end_headers()
        handler.wfile.write(body)

    @staticmethod
    def redirect_to(target: str) -> Callable[[BaseHTTPRequestHandler], None]:
        def answer(handler: BaseHTTPRequestHandler) -> None:
            handler.send_response(302)
            handler.send_header("Location", target)
            handler.send_header("Content-Length", "0")
            handler.end_headers()

        return answer

    def test_a_request_with_a_key_never_follows_a_redirect_to_another_host(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            picture = Path(directory) / "ref.png"
            picture.write_bytes(b"\x89PNG\r\n\x1a\nvalid-png")

            def query(base: str) -> object:
                return provider_adapters._request_json(
                    f"{base}/task", provider="seedance", method="GET", token="SECRET"
                )

            def create(base: str) -> object:
                return provider_adapters._request_json(
                    f"{base}/tasks",
                    provider="hiapi",
                    body={"model": "m"},
                    token="SECRET",
                    extra_headers={"X-Api-Key": "SECRET"},
                )

            def upload(base: str) -> object:
                return provider_adapters._upload_hiapi_media(
                    picture, base=base, token="SECRET", media_kind="image"
                )

            def edit(base: str) -> object:
                with mock.patch.object(
                    provider_adapters, "_base_url", return_value=base
                ), mock.patch.dict(
                    os.environ,
                    {"OPENAI_API_KEY": "SECRET", "OPENAI_IMAGE_MODEL": "gpt-image-2.6"},
                ):
                    return provider_adapters._run_openai(
                        {
                            "modality": "image",
                            "prompt": "Portrait edit",
                            "project_root": directory,
                            "output_root": directory,
                            "references": ["ref.png"],
                            "outputs": ["out.png"],
                            "parameters": {},
                        }
                    )

            for send in (query, create, upload, edit):
                with self.subTest(request=send.__name__), self.server(
                    self.answer_json
                ) as (other, other_saw), self.server(
                    self.redirect_to(f"{other}/steal")
                ) as (base, base_saw):
                    with self.assertRaises(provider_adapters.AdapterFailure) as raised:
                        send(base)
                    self.assertEqual(base_saw[0]["authorization"], "Bearer SECRET")
                    self.assertEqual(other_saw, [])
                    public = raised.exception.public("seedance")
                    self.assertEqual(public["category"], "configuration")
                    self.assertFalse(public["retryable"])
                    self.assertTrue(public["detail"])

    def test_a_redirect_within_the_same_host_still_works_with_the_key(self) -> None:
        def answer(handler: BaseHTTPRequestHandler) -> None:
            if handler.path == "/task":
                self.redirect_to("/task/")(handler)
            else:
                self.answer_json(handler)

        with self.server(answer) as (base, saw):
            document, _ = provider_adapters._request_json(
                f"{base}/task", provider="seedance", method="GET", token="SECRET"
            )
        self.assertEqual(document["id"], "evil")
        self.assertEqual([item["authorization"] for item in saw], ["Bearer SECRET"] * 2)

    def test_a_proxy_login_is_not_mistaken_for_a_provider_key(self) -> None:
        paths: list[str] = []

        def proxy(handler: BaseHTTPRequestHandler) -> None:
            paths.append(handler.path)
            if len(paths) % 2:
                self.redirect_to("http://cdn-b.test/out.mp4")(handler)
            else:
                handler.send_response(200)
                handler.send_header("Content-Length", str(len(self.MP4)))
                handler.end_headers()
                handler.wfile.write(self.MP4)

        with self.server(proxy) as (base, saw), tempfile.TemporaryDirectory() as directory:
            address = base.replace("http://", "http://user:pass@")
            with mock.patch.dict(
                os.environ, {"http_proxy": address, "no_proxy": "", "NO_PROXY": ""}
            ):
                path = self.download("http://cdn-a.test", directory)
                self.assertEqual(path.read_bytes(), self.MP4)
                self.assertIn("proxy-authorization", saw[0])
                # A key still stays home behind the same proxy.
                paths.clear()
                with self.assertRaises(provider_adapters.AdapterFailure) as raised:
                    provider_adapters._request_json(
                        "http://api.test/task",
                        provider="seedance",
                        method="GET",
                        token="SECRET",
                    )
        self.assertEqual(raised.exception.code, "redirected_to_other_host")
        self.assertEqual(paths, ["http://api.test/task"])

    def test_a_server_error_with_a_cut_off_body_is_still_a_server_error(self) -> None:
        def answer(handler: BaseHTTPRequestHandler) -> None:
            handler.protocol_version = "HTTP/1.1"
            handler.send_response(503)
            handler.send_header("Transfer-Encoding", "chunked")
            handler.end_headers()
            handler.wfile.write(b"4c4b40\r\nonly the start")
            handler.close_connection = True

        with self.server(answer) as (base, _):
            with self.assertRaises(provider_adapters.AdapterFailure) as raised:
                provider_adapters._request_json(
                    f"{base}/task", provider="seedance", method="GET", token="SECRET"
                )
        self.assertEqual(raised.exception.http_status, 503)
        self.assertTrue(raised.exception.retryable)

    def test_a_file_of_another_type_says_why_it_was_not_kept(self) -> None:
        def picture(handler: BaseHTTPRequestHandler) -> None:
            handler.send_response(200)
            handler.end_headers()
            handler.wfile.write(b"\x89PNG\r\n\x1a\nvalid-png")

        with self.server(picture) as (base, _), tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(provider_adapters.AdapterFailure) as raised:
                self.download(base, directory)
        self.assertIn(".mp4", raised.exception.public("seedance")["detail"])

    def download(self, base: str, directory: str) -> Path:
        """`_download` insists on HTTPS; only the scheme is swapped for the local server."""
        real_open = provider_adapters._open

        def plain(request: urllib.request.Request, timeout: float) -> object:
            return real_open(
                urllib.request.Request(  # noqa: S310  # this machine's own test server
                    request.full_url.replace("https://", "http://", 1),
                    headers=dict(request.headers),
                ),
                timeout,
            )

        with mock.patch.object(provider_adapters, "_open", plain):
            path = provider_adapters._download(
                {"output_root": directory},
                base.replace("http://", "https://") + "/out.mp4",
                "video/out.mp4",
            )
        assert isinstance(path, Path)
        return path

    def test_a_cut_off_download_is_retryable_and_leaves_nothing_behind(self) -> None:
        def short(handler: BaseHTTPRequestHandler) -> None:
            handler.send_response(200)
            handler.send_header("Content-Length", "5000000")
            handler.end_headers()
            handler.wfile.write(self.MP4)

        def short_chunked(handler: BaseHTTPRequestHandler) -> None:
            handler.protocol_version = "HTTP/1.1"
            handler.send_response(200)
            handler.send_header("Transfer-Encoding", "chunked")
            handler.end_headers()
            handler.wfile.write(b"%x\r\n%s\r\n" % (len(self.MP4), self.MP4))
            handler.wfile.write(b"4c4b40\r\nonly the start")
            handler.close_connection = True

        for answer in (short, short_chunked):
            with self.subTest(answer=answer.__name__), self.server(
                answer
            ) as (base, _), tempfile.TemporaryDirectory() as directory:
                with self.assertRaises(provider_adapters.AdapterFailure) as raised:
                    self.download(base, directory)
                self.assertTrue(raised.exception.retryable)
                self.assertEqual(raised.exception.category, "network")
                self.assertEqual(list(Path(directory).iterdir()), [])

    def test_a_whole_download_is_kept_however_its_length_is_declared(self) -> None:
        def declared(handler: BaseHTTPRequestHandler) -> None:
            handler.send_response(200)
            handler.send_header("Content-Length", str(len(self.MP4)))
            handler.end_headers()
            handler.wfile.write(self.MP4)

        def undeclared(handler: BaseHTTPRequestHandler) -> None:
            handler.send_response(200)
            handler.end_headers()
            handler.wfile.write(self.MP4)

        def chunked(handler: BaseHTTPRequestHandler) -> None:
            handler.protocol_version = "HTTP/1.1"
            handler.send_response(200)
            handler.send_header("Transfer-Encoding", "chunked")
            # Meaningless next to chunked framing, and some gateways send it.
            handler.send_header("Content-Length", "7")
            handler.end_headers()
            handler.wfile.write(b"%x\r\n%s\r\n0\r\n\r\n" % (len(self.MP4), self.MP4))
            handler.close_connection = True

        with self.server(declared) as (cdn, _):
            for answer in (declared, undeclared, chunked, self.redirect_to(f"{cdn}/x")):
                with self.subTest(answer=answer.__name__), self.server(
                    answer
                ) as (base, _), tempfile.TemporaryDirectory() as directory:
                    self.assertEqual(self.download(base, directory).read_bytes(), self.MP4)


if __name__ == "__main__":
    unittest.main()
