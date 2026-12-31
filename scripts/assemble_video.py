import json
import os
import subprocess
import requests
import uuid
import math
import wave
import struct
import re
import difflib
import sys
import traceback
from pathlib import Path


# Show the real reason when an ffmpeg command fails (ffmpeg writes it to stderr).
_real_run = subprocess.run


def _run(cmd, *args, **kwargs):
    if kwargs.get("check") and not kwargs.get("capture_output") and isinstance(cmd, list) and cmd and cmd[0] == "ffmpeg":
        kwargs2 = dict(kwargs)
        kwargs2.update({"capture_output": True, "text": True, "check": False})
        result = _real_run(cmd, *args, **kwargs2)
        if result.returncode != 0:
            raise RuntimeError(
                f"ffmpeg failed (exit {result.returncode}).\nCOMMAND: {' '.join(str(c) for c in cmd)[:900]}\nSTDERR TAIL:\n{result.stderr[-2500:]}"
            )
        return result
    return _real_run(cmd, *args, **kwargs)


subprocess.run = _run


manifest = json.loads(os.environ["ASSETS_MANIFEST"])
episode_id = manifest["episode_id"]
assets = manifest["files"]
scene_count = int(manifest.get("scene_count", 15))
if scene_count < 1 or scene_count > 24:
    raise RuntimeError(f"scene_count must be between 1 and 24; got {scene_count}")
work = Path("work")
work.mkdir(exist_ok=True)

# Support both legacy per-scene audio and the current single-track manifest.
image_keys = []
missing_images = []
for i in range(1, scene_count + 1):
    candidates = [f"{episode_id}_{i}.png", f"{episode_id}_{i}.jpg", f"{episode_id}_{i}.jpeg"]
    match = next((key for key in candidates if key in assets), None)
    if match:
        image_keys.append(match)
    else:
        missing_images.append(candidates)
if missing_images:
    raise RuntimeError(f"Missing scene image file IDs in manifest (accepted .png/.jpg/.jpeg): {missing_images}")

legacy_audio = "story.json" in assets and all((f"scene_{i}.wav" in assets or f"scene_{i}.mp3" in assets) for i in range(1, scene_count + 1))
flat_audio = "narration.wav" in assets and ("subtitles.srt" in assets or bool(manifest.get("subtitles_text")) or bool(manifest.get("auto_transcribe_subtitles")))
if not legacy_audio and not flat_audio:
    raise RuntimeError("Manifest needs either story.json + scene_N.wav files or narration.wav + subtitles.srt.")

oauth_client_id = os.environ["GOOGLE_CLIENT_ID"]
oauth_client_secret = os.environ["GOOGLE_CLIENT_SECRET"]
oauth_refresh_token = os.environ["GOOGLE_REFRESH_TOKEN"]
token_response = requests.post(
    "https://oauth2.googleapis.com/token",
    data={"client_id": oauth_client_id, "client_secret": oauth_client_secret,
          "refresh_token": oauth_refresh_token, "grant_type": "refresh_token"},
    timeout=60,
)
if not token_response.ok:
    raise RuntimeError(f"Google OAuth token refresh failed: HTTP {token_response.status_code}: {token_response.text}")
user_access_token = token_response.json()["access_token"]
session = requests.Session()
session.headers.update({"Authorization": f"Bearer {user_access_token}"})


def _report_failure(exc_type, exc, tb):
    """Write the error into the episode's Drive folder so it can be read without GitHub logs."""
    text = "".join(traceback.format_exception(exc_type, exc, tb))
    sys.stderr.write(text)
    try:
        target = manifest.get("output_folder_id") or os.environ["OUTPUT_DRIVE_FOLDER_ID"]
        boundary = "err_" + uuid.uuid4().hex
        meta = json.dumps({"name": f"{episode_id}_render_error.txt", "mimeType": "text/plain", "parents": [target]}).encode("utf-8")
        body = (
            b"--" + boundary.encode() + b"\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n" + meta
            + b"\r\n--" + boundary.encode() + b"\r\nContent-Type: text/plain\r\n\r\n" + text.encode("utf-8")
            + b"\r\n--" + boundary.encode() + b"--"
        )
        requests.post(
            "https://www.googleapis.com/upload/drive/v3/files?uploadType=multipart&supportsAllDrives=true",
            data=body,
            headers={"Authorization": f"Bearer {user_access_token}", "Content-Type": f"multipart/related; boundary={boundary}"},
            timeout=120,
        )
    except Exception as report_error:
        sys.stderr.write(f"Could not write the error report to Drive: {report_error}\n")


sys.excepthook = _report_failure

def download_drive_file(file_id, destination):
    url = f"https://www.googleapis.com/drive/v3/files/{file_id}?alt=media&supportsAllDrives=true"
    response = session.get(url, timeout=180)
    if response.status_code == 404:
        raise RuntimeError(f"Google Drive returned 404 for file ID {file_id}. Check account access.")
    response.raise_for_status()
    Path(destination).write_bytes(response.content)

def probe_duration(path):
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
        check=True, capture_output=True, text=True
    )
    duration = float(result.stdout.strip())
    if duration <= 0:
        raise RuntimeError(f"Invalid audio duration for {path}")
    return duration

def srt_time_to_seconds(value):
    hours, minutes, remainder = value.replace(",", ".").split(":")
    return int(hours) * 3600 + int(minutes) * 60 + float(remainder)

def parse_srt_cues(path):
    raw = Path(path).read_text(encoding="utf-8-sig")
    cues = []
    for part in re.split(r"\n\s*\n", raw.strip()):
        lines = part.splitlines()
        timing_index = next((i for i, line in enumerate(lines) if "-->" in line), None)
        if timing_index is None:
            continue
        timing_match = re.search(
            r"(\d{2}:\d{2}:\d{2}[,.]\d{3})\s*-->\s*(\d{2}:\d{2}:\d{2}[,.]\d{3})",
            lines[timing_index],
        )
        if not timing_match:
            continue
        left, right = timing_match.group(1), timing_match.group(2)
        caption = " ".join(lines[timing_index + 1:]).strip()
        if caption:
            cues.append((srt_time_to_seconds(left), srt_time_to_seconds(right), caption))
    return cues

image_paths = {}
for i, key in enumerate(image_keys, start=1):
    extension = Path(key).suffix.lower()
    if extension not in {".png", ".jpg", ".jpeg"}:
        raise RuntimeError(f"Unsupported scene image extension for {key}")
    destination = work / f"scene_{i:02d}{extension}"
    download_drive_file(assets[key], destination)
    image_paths[i] = destination

if flat_audio and not legacy_audio:
    download_drive_file(assets["narration.wav"], work / "narration.wav")
    if manifest.get("subtitles_text"):
        (work / "subtitles.srt").write_text(manifest["subtitles_text"], encoding="utf-8")
    elif "subtitles.srt" in assets:
        download_drive_file(assets["subtitles.srt"], work / "subtitles.srt")
    else:
        (work / "subtitles.srt").write_text("", encoding="utf-8")
    cues = parse_srt_cues(work / "subtitles.srt")
    if not cues and not manifest.get("auto_transcribe_subtitles"):
        raise RuntimeError("The subtitles.srt file contains no valid subtitle cues.")
    if any(start < 0 or end <= start for start, end, _ in cues):
        raise RuntimeError("Invalid subtitle cue timing.")
    total_duration = probe_duration(work / "narration.wav")
    if total_duration < 10 or total_duration > 120:
        raise RuntimeError(f"Unexpected narration duration: {total_duration:.2f}s")
    # Source SRT timings are not stretched to fit the voice duration. They are
    # used only as a text reference; subtitles are timed from the actual narration.
    # SRT cue count is independent of scene count; distribute the still images
    # evenly over the narration while preserving the original subtitle timings.
    scene_durations = [total_duration / scene_count] * scene_count
    scene_durations[-1] = total_duration - sum(scene_durations[:-1])
    normalized = work / "narration_normalized.wav"
    subprocess.run([
        "ffmpeg", "-y", "-i", str(work / "narration.wav"),
        "-af", "aresample=48000,aformat=sample_fmts=s16:channel_layouts=stereo",
        "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(normalized)
    ], check=True)
    normalized.replace(work / "narration.wav")
else:
    for i in range(1, scene_count + 1):
        audio_ext = "mp3" if f"scene_{i}.mp3" in assets else "wav"
        source_audio = work / f"scene_{i:02d}_source.{audio_ext}"
        download_drive_file(assets[f"scene_{i}.{audio_ext}"], source_audio)
        # Convert either ElevenLabs MP3 or legacy WAV into a real PCM WAV for the renderer.
        subprocess.run([
            "ffmpeg", "-y", "-i", str(source_audio),
            "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le",
            str(work / f"scene_{i:02d}.wav")
        ], check=True)
    download_drive_file(assets["story.json"], work / "story.json")
    story = json.loads((work / "story.json").read_text(encoding="utf-8"))
    scenes = story.get("scenes", [])[:scene_count]
    if len(scenes) < scene_count:
        raise RuntimeError(f"Expected at least {scene_count} story scenes; received {len(scenes)}")
    scene_durations = []
    for i, scene in enumerate(scenes, start=1):
        if not str(scene.get("narration_line", "")).strip():
            raise RuntimeError(f"Scene {i} has no narration_line")
        scene_durations.append(probe_duration(work / f"scene_{i:02d}.wav"))
    total_duration = sum(scene_durations)
    if total_duration < 10 or total_duration > 120:
        raise RuntimeError(f"Unexpected total narration duration: {total_duration:.2f}s")
    normalized_dir = work / "normalized_voice"
    normalized_dir.mkdir(exist_ok=True)
    voice_list = work / "voice_segments_normalized.txt"
    with voice_list.open("w", encoding="utf-8") as fp:
        for i, duration in enumerate(scene_durations, start=1):
            source = work / f"scene_{i:02d}.wav"
            normalized = normalized_dir / f"scene_{i:02d}.wav"
            fade = min(0.02, duration / 10.0)
            fade_out_start = max(0.0, duration - fade)
            subprocess.run([
                "ffmpeg", "-y", "-i", str(source), "-af",
                f"aresample=48000,aformat=sample_fmts=s16:channel_layouts=stereo,afade=t=in:st=0:d={fade:.6f},afade=t=out:st={fade_out_start:.6f}:d={fade:.6f}",
                "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(normalized)
            ], check=True)
            fp.write(f"file '{normalized.resolve().as_posix()}'\n")
    subprocess.run([
        "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(voice_list),
        "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(work / "narration.wav")
    ], check=True)
    def srt_time(seconds):
        ms = round(seconds * 1000)
        return f"{ms // 3600000:02d}:{(ms // 60000) % 60:02d}:{(ms // 1000) % 60:02d},{ms % 1000:03d}"
    subtitle_blocks = []
    cursor = 0.0
    for i, (scene, duration) in enumerate(zip(scenes, scene_durations), start=1):
        caption = str(scene["narration_line"]).strip()
        subtitle_blocks.append(f"{i}\n{srt_time(cursor)} --> {srt_time(cursor + duration)}\n{caption}")
        cursor += duration
    (work / "subtitles.srt").write_text("\n\n".join(subtitle_blocks) + "\n", encoding="utf-8")


# Compose an original, royalty-free 60-second instrumental bed locally.
# Soft pads + gentle piano-like plucks; darker harmony for crime/mystery stories.
def make_background_music(path, category, duration, sample_rate=22050):
    is_crime = "crime" in str(category).lower() or "mystery" in str(category).lower()
    if is_crime:
        progression = [(146.83, 174.61, 220.00), (130.81, 155.56, 196.00),
                      (116.54, 146.83, 174.61), (130.81, 155.56, 196.00)]
    else:
        progression = [(130.81, 164.81, 196.00), (110.00, 130.81, 164.81),
                      (146.83, 174.61, 220.00), (98.00, 130.81, 164.81)]
    melody = [392.00, 440.00, 493.88, 440.00, 392.00, 329.63,
              349.23, 392.00, 440.00, 392.00, 329.63, 293.66]
    total = int(duration * sample_rate)
    samples = bytearray()
    for n in range(total):
        t = n / sample_rate
        chord = progression[int(t // 4) % len(progression)]
        # Slow, warm chord pad.
        pad = 0.0
        for f in chord:
            phase = 2 * math.pi * f * t
            pad += 0.55 * math.sin(phase) + 0.12 * math.sin(2 * phase)
        pad *= 0.12 / len(chord)
        # Soft repeating piano-like notes, deliberately sparse beneath speech.
        beat = t % 1.5
        note_index = int(t // 1.5) % len(melody)
        note_freq = melody[note_index]
        pluck_env = math.exp(-3.8 * beat)
        pluck = (math.sin(2 * math.pi * note_freq * beat)
                 + 0.25 * math.sin(2 * math.pi * note_freq * 2 * beat))
        pluck *= 0.035 * pluck_env
        # Gentle fade at both ends to avoid clicks or a harsh ending.
        fade_in = min(1.0, t / 2.0)
        value = (pad + pluck) * fade_in * 3.0
        value = max(-0.95, min(0.95, value))
        samples.extend(struct.pack("<h", int(value * 32767)))
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(sample_rate)
        audio.writeframes(samples)

make_background_music(work / "background_music.wav", manifest.get("category", "general"), duration=total_duration)


# ---------------------------------------------------------------------------
# Caption looks, one per story type.
#
# Every look uses the Revid "Gram" geometry: UPPERCASE, left aligned block in the
# lower third, soft drop shadow, words fade in one by one. Short captions stay on
# one line; longer ones are stacked and one word gets a line of its own at a much
# larger size (exactly like Revid's "EVERYONE LOVED / THE / OCEAN").
# What changes per story type is the font and an optional accent colour for the
# enlarged word.
#
# A manifest can optionally override the look with caption_profile:
# animal | emotional | crime | gta6 | gram
# ---------------------------------------------------------------------------
GRAM_LOOK = {"font": "Inter Black", "bold": 0, "accent": None, "animation": "fade", "size": 66, "outline": 0, "char_w": 0.68}
caption_profiles = {
    "animal": dict(GRAM_LOOK),   # exact Revid Gram look
    "gram": dict(GRAM_LOOK),
    "emotional": {"font": "DM Serif Display", "bold": 0, "accent": "&H0059D8FF", "animation": "fade", "size": 74, "outline": 3, "char_w": 0.62},
    "crime": {"font": "Anton", "bold": 0, "accent": "&H003C3CFF", "animation": "reveal", "size": 82, "outline": 3, "char_w": 0.50},
    "gta6": {"font": "Poppins ExtraBold", "bold": 0, "accent": "&H0000D7FF", "animation": "pop", "size": 64, "outline": 3, "char_w": 0.72},
}
category = str(manifest.get("category", "general")).strip().lower().replace("-", "_").replace(" ", "_")
profile_key = str(manifest.get("caption_profile", "")).strip().lower()
if not profile_key:
    if "gta" in category or "gaming" in category:
        profile_key = "gta6"
    elif "crime" in category or "mystery" in category:
        profile_key = "crime"
    elif "emotional" in category:
        profile_key = "emotional"
    elif "animal" in category:
        profile_key = "animal"
    else:
        profile_key = "gram"
if profile_key not in caption_profiles:
    raise RuntimeError(f"Unknown caption_profile '{profile_key}'. Choose one of: {', '.join(caption_profiles)}")
caption_profile = caption_profiles[profile_key]


def pick_installed_font(wanted, fallback="DejaVu Sans"):
    """Return the wanted font when this runner has it, otherwise a safe fallback."""
    try:
        listing = subprocess.run(["fc-list", ":", "family"], capture_output=True, text=True, check=True).stdout.lower()
    except Exception:
        return fallback, False
    if wanted.lower() in listing:
        return wanted, True
    return fallback, False


ass_font, font_found = pick_installed_font(caption_profile["font"])
ass_style_bold = caption_profile["bold"] if font_found else 1
print(f"Caption look '{profile_key}': font '{ass_font}' ({'installed' if font_found else 'FALLBACK, wanted ' + caption_profile['font']}).")


def ass_time(seconds):
    total_cs = max(0, int(round(seconds * 100)))
    hours = total_cs // 360000
    minutes = (total_cs // 6000) % 60
    secs = (total_cs // 100) % 60
    centiseconds = total_cs % 100
    return f"{hours}:{minutes:02d}:{secs:02d}.{centiseconds:02d}"

def format_srt_timestamp(seconds):
    milliseconds = max(0, int(round(seconds * 1000)))
    hours = milliseconds // 3600000
    minutes = (milliseconds // 60000) % 60
    secs = (milliseconds // 1000) % 60
    millis = milliseconds % 1000
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def group_aligned_words(word_items, max_words=4, pause_threshold=0.55):
    groups = []
    current = []

    def flush():
        if not current:
            return
        group_words = list(current)
        start = max(0.0, group_words[0]["start"] - 0.015)
        end = min(total_duration, group_words[-1]["end"] + 0.08)
        if end <= start:
            end = min(total_duration, start + 0.25)
        groups.append({"start": start, "end": end, "words": group_words})
        current.clear()

    for item in word_items:
        if not item["text"]:
            continue
        if current:
            pause = item["start"] - current[-1]["end"]
            sentence_end = bool(re.search(r"[.!?][\"')\]]?$", current[-1]["text"]))
            if len(current) >= max_words or pause > pause_threshold or (sentence_end and len(current) >= 2):
                flush()
        current.append(item)
    flush()
    return groups


def transcribe_word_timestamps(audio_path):
    """Create word timestamps from the final narration audio; never estimate them from SRT."""
    model_name = os.environ.get("WHISPER_MODEL", "small.en").strip() or "small.en"
    compute_type = os.environ.get("WHISPER_COMPUTE_TYPE", "int8").strip() or "int8"
    try:
        from faster_whisper import WhisperModel
        print(f"Starting strict English word-level audio recognition with Whisper {model_name}...")
        model = WhisperModel(model_name, device="cpu", compute_type=compute_type)
        segments, info = model.transcribe(
            str(audio_path),
            language="en",
            beam_size=5,
            word_timestamps=True,
            vad_filter=False,
            condition_on_previous_text=False,
            temperature=0.0,
        )
        result = []
        for segment in segments:
            for word in (segment.words or []):
                spoken_word = str(word.word or "").strip()
                if not spoken_word:
                    continue
                raw_start = getattr(word, "start", None)
                raw_end = getattr(word, "end", None)
                if raw_start is None or raw_end is None:
                    continue
                start = max(0.0, float(raw_start))
                end = min(total_duration, float(raw_end))
                if start >= total_duration or end <= start:
                    continue
                item = {"start": start, "end": end, "text": spoken_word}
                probability = getattr(word, "probability", None)
                if probability is not None:
                    item["probability"] = round(float(probability), 4)
                result.append(item)
        result.sort(key=lambda item: (item["start"], item["end"]))
        if len(result) < 5:
            raise RuntimeError(f"Whisper returned only {len(result)} valid word timestamps.")
        print(f"Whisper {model_name} timed {len(result)} spoken words from the final narration audio.")
        return result
    except Exception as exc:
        raise RuntimeError(
            "Strict subtitle timing failed. The render was stopped instead of "
            "inventing timings from the source SRT. Check the Whisper model download, "
            "audio file, and GitHub Actions logs. Original error: " + str(exc)
        ) from exc


# Keep the source script separately for a transcript comparison report.
source_srt_path = work / "subtitles_source.srt"
if (work / "subtitles.srt").exists():
    source_srt_path.write_text(
        (work / "subtitles.srt").read_text(encoding="utf-8-sig"), encoding="utf-8"
    )

aligned_words = transcribe_word_timestamps(work / "narration.wav")
caption_groups = group_aligned_words(aligned_words)
if not caption_groups:
    raise RuntimeError("No caption groups were created from the actual narration audio.")

aligned_srt_blocks = []
for index, group in enumerate(caption_groups, start=1):
    caption = " ".join(word["text"] for word in group["words"])
    aligned_srt_blocks.append(
        f"{index}\n{format_srt_timestamp(group['start'])} --> "
        f"{format_srt_timestamp(group['end'])}\n{caption}"
    )
(work / "subtitles.srt").write_text(
    "\n\n".join(aligned_srt_blocks) + "\n", encoding="utf-8"
)

source_cues_for_audit = parse_srt_cues(source_srt_path) if source_srt_path.exists() else []
source_tokens = [
    normalized for _, _, caption in source_cues_for_audit
    for token in caption.split()
    if (normalized := re.sub(r"[^A-Z0-9']", "", token.upper()))
]
recognized_tokens = [
    normalized for item in aligned_words
    if (normalized := re.sub(r"[^A-Z0-9']", "", item["text"].upper()))
]
script_match_ratio = (
    difflib.SequenceMatcher(a=source_tokens, b=recognized_tokens, autojunk=False).ratio()
    if source_tokens else None
)
word_timing_payload = {
    "episode_id": episode_id,
    "audio_file": "narration.wav",
    "method": "faster-whisper audio-derived word timestamps",
    "model": os.environ.get("WHISPER_MODEL", "small.en"),
    "audio_duration_seconds": round(total_duration, 3),
    "word_count": len(aligned_words),
    "words": [
        {
            "index": index,
            "text": item["text"],
            "start_seconds": round(item["start"], 3),
            "end_seconds": round(item["end"], 3),
            **({"probability": item["probability"]} if "probability" in item else {}),
        }
        for index, item in enumerate(aligned_words, start=1)
    ],
}
(work / "word_timestamps.json").write_text(
    json.dumps(word_timing_payload, ensure_ascii=False, indent=2), encoding="utf-8"
)
alignment_report = {
    "episode_id": episode_id,
    "status": "audio_timed",
    "method": "faster-whisper word-level timestamps from the exact narration audio used in the MP4",
    "model": os.environ.get("WHISPER_MODEL", "small.en"),
    "audio_duration_seconds": round(total_duration, 3),
    "word_count": len(aligned_words),
    "subtitle_cue_count": len(caption_groups),
    "source_script_word_count": len(source_tokens),
    "recognized_audio_word_count": len(recognized_tokens),
    "source_script_match_ratio": round(script_match_ratio, 4) if script_match_ratio is not None else None,
    "source_script_match_warning": bool(script_match_ratio is not None and script_match_ratio < 0.85),
    "note": "Subtitle text and timing are generated from the final narration audio. The source SRT is used only as a text comparison reference.",
}
(work / "alignment_report.json").write_text(
    json.dumps(alignment_report, ensure_ascii=False, indent=2), encoding="utf-8"
)
if alignment_report["source_script_match_warning"]:
    print(
        "WARNING: Audio transcript differs from the source subtitle/script text "
        f"(match ratio {script_match_ratio:.3f}). Captions still follow the spoken audio."
    )
print(
    f"Created {len(caption_groups)} subtitle cues from {len(aligned_words)} spoken words; "
    "no proportional-timing fallback was used."
)


ass_events = []
stop_words = {
    "A", "AN", "AND", "ARE", "AS", "AT", "BE", "BY", "FOR", "FROM",
    "HE", "HER", "HIS", "IN", "INTO", "IS", "IT", "ITS", "OF", "ON",
    "OR", "SHE", "THE", "THEIR", "THEM", "THEN", "THEY", "THIS", "TO",
    "WAS", "WE", "WERE", "WITH"
}
font_size = caption_profile["size"]
accent = caption_profile["accent"]
char_w = caption_profile["char_w"]
outline = caption_profile["outline"]
edge = r'\bord' + str(outline) + r'\3c&H101010&\shad3\4c&H000000&\4a&H55&\blur1'
MAX_SINGLE_LINE_CHARS = 17      # shorter captions stay on one line, all words the same size
BLOCK_CENTER_Y = 1400           # about 73% down the frame, like Revid
BLOCK_LEFT_X = 110
MAX_BLOCK_WIDTH = 860
BIG_WORD_SCALES = [2.5, 1.7, 2.2, 1.6]   # one line is enlarged; the size changes from caption to caption


def layout_group(words, group_number):
    """Revid Gram stacking: a short caption is one line; a longer one is split so that a
    single word gets a line of its own and is shown much larger than the rest."""
    if len(words) == 1 or len(" ".join(words)) <= MAX_SINGLE_LINE_CHARS:
        return [{"words": list(range(len(words))), "scale": 1.0, "big": False}]
    if len(words) == 2:
        plan = [([0], False), ([1], True)]
    elif len(words) == 3:
        plan = [([0, 1], False), ([2], True)]
    else:
        plan = [([0, 1], False), ([2], True), (list(range(3, len(words))), False)]
    lines = []
    for indexes, big in plan:
        scale = 1.0
        if big:
            scale = BIG_WORD_SCALES[group_number % len(BIG_WORD_SCALES)]
            longest = max(len(words[i]) for i in indexes)
            # never let the enlarged word run off the frame
            scale = max(1.25, min(scale, MAX_BLOCK_WIDTH / (longest * char_w * font_size)))
        lines.append({"words": indexes, "scale": scale, "big": big})
    return lines


for group_number, group in enumerate(caption_groups):
    group_words = group["words"]
    words = [item["text"].upper() for item in group_words]
    if not words:
        continue

    lines = layout_group(words, group_number)
    big_line = next((ln for ln in lines if ln["big"]), None)
    accent_index = -1
    if accent:
        if big_line:
            accent_index = big_line["words"][0]
        else:
            choices = [
                (i, word.strip(".,!?;:\"'"))
                for i, word in enumerate(words)
                if word.strip(".,!?;:\"'").upper() not in stop_words
            ]
            accent_index = max(choices, key=lambda item: (len(item[1]), item[0]))[0] if choices else len(words) - 1

    # vertical stacking: each line is as tall as its font, the block stays centred
    heights = [round(font_size * ln["scale"] * (0.98 if ln["big"] else 1.22)) for ln in lines]
    top = BLOCK_CENTER_Y - sum(heights) / 2
    centres = []
    for height in heights:
        centres.append(round(top + height / 2))
        top += height

    group_start = group["start"]
    group_end = group["end"]

    # The new word appears at its detected spoken start time. Earlier words
    # remain visible until the next word arrives, keeping captions in sync.
    for reveal_index, word_item in enumerate(group_words):
        stage_start = max(group_start, word_item["start"])
        if reveal_index < len(group_words) - 1:
            stage_end = min(group_end, group_words[reveal_index + 1]["start"])
        else:
            stage_end = group_end
        if stage_end <= stage_start:
            stage_end = min(group_end, stage_start + 0.08)
        if stage_end <= stage_start:
            continue
        fade_ms = min(160, max(70, round((stage_end - stage_start) * 300)))

        for line, y in zip(lines, centres):
            line_size = round(font_size * line["scale"])
            rendered = []
            for word_index in line["words"]:
                if word_index > reveal_index:
                    continue
                safe_word = words[word_index].replace("{", r"\{").replace("}", r"\}")
                if word_index == reveal_index:
                    color = "&H000000FF"  # active spoken word: red
                elif accent and word_index == accent_index:
                    color = accent
                else:
                    color = "&H00FFFFFF"
                base = r'{\\fs' + str(line_size) + r'\\c' + color + edge
                if word_index == reveal_index:
                    animation = caption_profile["animation"]
                    pop_scale = 118 if line_size <= font_size * 1.25 else 108
                    if animation == "pop":
                        style = (base + r'\\alpha&HFF&\\fscx' + str(pop_scale) + r'\\fscy' + str(pop_scale)
                                 + r'\\t(0,' + str(min(140, fade_ms)) + r',\\alpha&H00&\\fscx100\\fscy100)}')
                    elif animation == "reveal":
                        style = (base + r'\\alpha&HFF&\\fscx' + str(pop_scale) + r'\\fscy' + str(pop_scale)
                                 + r'\\t(0,' + str(min(120, fade_ms)) + r',\\alpha&H00&\\fscx100\\fscy100)}')
                    else:
                        style = (base + r'\\alpha&HFF&\\fscx' + str(pop_scale) + r'\\fscy' + str(pop_scale)
                                 + r'\\t(0,' + str(fade_ms) + r',\\alpha&H00&\\fscx100\\fscy100)}')
                else:
                    style = base + r'\\alpha&H00&\\fscx100\\fscy100}'

                rendered.append(style + safe_word)
            if rendered:
                pos = r'{\an4\pos(' + str(BLOCK_LEFT_X) + ',' + str(y) + r')}'
                ass_events.append(
                    f'Dialogue: 0,{ass_time(stage_start)},{ass_time(stage_end)},Default,,0,0,0,,'
                    + pos + ' '.join(rendered)
                )

ass_header = f"""[Script Info]
Title: Story-aware caption profile renderer
ScriptType: v4.00+
WrapStyle: 2
ScaledBorderAndShadow: yes
PlayResX: 1080
PlayResY: 1920

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,{ass_font},38,&H00FFFFFF,&H00FFFFFF,&H00101010,&H80000000,{ass_style_bold},0,0,0,100,100,0,0,1,1,3,1,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
(work / "subtitles.ass").write_text(ass_header + "\n".join(ass_events) + "\n", encoding="utf-8")


FPS = 30


def motion_filter(scene_number, duration, seed):
    """Slow camera move for one still image. Seven different moves are rotated so that
    neighbouring scenes never move the same way (Revid uses a different move per image)."""
    frames = max(2, round(duration * FPS))
    p = f"(on/{frames - 1})"
    centre_x = "(iw-iw/zoom)/2"
    centre_y = "(ih-ih/zoom)/2"
    moves = [
        ("push in",        f"1.0+0.10*{p}",  centre_x,                       centre_y),
        ("pan right",      "1.10",           f"(iw-iw/zoom)*{p}",            centre_y),
        ("pull out",       f"1.10-0.10*{p}", centre_x,                       centre_y),
        ("pan left",       "1.10",           f"(iw-iw/zoom)*(1-{p})",        centre_y),
        ("drift up",       "1.10",           centre_x,                       f"(ih-ih/zoom)*(1-{p})"),
        ("diagonal push",  f"1.0+0.12*{p}",  "(iw-iw/zoom)*0.7",             "(ih-ih/zoom)*0.3"),
        ("drift down",     "1.10",           centre_x,                       f"(ih-ih/zoom)*{p}"),
    ]
    name, z, x, y = moves[(seed + scene_number * 3) % len(moves)]
    # Work on a 2x upscaled picture so the slow move stays smooth (no pixel jitter).
    video_filter = (
        "scale=2160:3840:force_original_aspect_ratio=increase:flags=lanczos,crop=2160:3840,setsar=1,"
        f"zoompan=z='{z}':x='{x}':y='{y}':d=1:s=1080x1920:fps={FPS}"
    )
    return name, video_filter


motion_seed = sum(ord(ch) for ch in str(episode_id)) % 7
clips_list = work / "clips.txt"
with clips_list.open("w", encoding="utf-8") as fp:
    for i, duration in enumerate(scene_durations, start=1):
        clip = work / f"scene_clip_{i:02d}.mp4"
        move_name, video_filter = motion_filter(i, duration, motion_seed)
        print(f"Scene {i}: {move_name}")
        # CRF 12 is visually lossless for the intermediate clips and much smaller than CRF 0.
        clip_cmd = [
            "ffmpeg", "-y", "-loop", "1", "-framerate", str(FPS),
            "-i", str(image_paths[i]),
            "-t", f"{duration:.6f}", "-vf", video_filter,
            "-an", "-c:v", "libx264", "-preset", "veryfast",
            "-crf", "12", "-pix_fmt", "yuv420p", str(clip)
        ]
        subprocess.run(clip_cmd, check=True)
        fp.write(f"file '{clip.resolve().as_posix()}'\n")

output = work / f"{episode_id}_final_elevenlabs_mix.mp4"
filter_complex = (
    f"[1:a]apad,atrim=duration={total_duration:.6f},"
    "volume=1.0[voice];"
    f"[2:a]volume=1.10,afade=t=in:st=0:d={min(2.0,total_duration):.6f}[music];"
    "[voice][music]amix=inputs=2:duration=longest:dropout_transition=2,"
    "alimiter=limit=0.95,loudnorm=I=-16:TP=-1.5:LRA=7[aout]"
)
cmd = [
    "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(clips_list),
    "-i", str(work / "narration.wav"),
    "-i", str(work / "background_music.wav"),
    "-filter_complex", filter_complex,
    "-map", "0:v", "-map", "[aout]",
    "-vf", "subtitles=work/subtitles.ass",
    "-r", "30", "-t", f"{total_duration:.6f}", "-c:v", "libx264", "-preset", "slow",
    "-b:v", "5M", "-maxrate", "8M", "-bufsize", "12M", "-tune", "stillimage",
    "-profile:v", "high", "-level", "4.2", "-pix_fmt", "yuv420p",
    "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(output)
]
subprocess.run(cmd, check=True)

# Upload using the same user OAuth access token used for downloads.
# The final video goes into the episode's own Drive folder when the manifest names one.
folder_id = manifest.get("output_folder_id") or os.environ["OUTPUT_DRIVE_FOLDER_ID"]
boundary = "chatgpt_" + uuid.uuid4().hex
metadata = json.dumps({
    "name": f"{episode_id}_final_revised.mp4",
    "mimeType": "video/mp4",
    "parents": [folder_id],
}).encode("utf-8")
media = output.read_bytes()
body = (
    b"--" + boundary.encode() + b"\r\n"
    b"Content-Type: application/json; charset=UTF-8\r\n\r\n"
    + metadata + b"\r\n"
    + b"--" + boundary.encode() + b"\r\n"
    b"Content-Type: video/mp4\r\n\r\n"
    + media + b"\r\n"
    + b"--" + boundary.encode() + b"--"
)
upload = requests.post(
    "https://www.googleapis.com/upload/drive/v3/files?uploadType=multipart&supportsAllDrives=true&fields=id,name,mimeType,webViewLink",
    data=body,
    headers={
        "Authorization": f"Bearer {user_access_token}",
        "Content-Type": f"multipart/related; boundary={boundary}",
    },
    timeout=600,
)
if not upload.ok:
    raise RuntimeError(
        f"Google Drive upload failed: HTTP {upload.status_code}: {upload.text}"
    )
uploaded = upload.json() 

def upload_sidecar(local_name, drive_name, mime_type):
    path = work / local_name
    if not path.exists():
        raise RuntimeError(f"Expected subtitle sidecar was not generated: {local_name}")
    side_boundary = "sidecar_" + uuid.uuid4().hex
    side_metadata = json.dumps({
        "name": drive_name,
        "mimeType": mime_type,
        "parents": [folder_id],
    }).encode("utf-8")
    side_media = path.read_bytes()
    side_body = (
        b"--" + side_boundary.encode() + b"\\r\\n"
        b"Content-Type: application/json; charset=UTF-8\\r\\n\\r\\n"
        + side_metadata + b"\\r\\n"
        + b"--" + side_boundary.encode() + b"\\r\\n"
        + f"Content-Type: {mime_type}\\r\\n\\r\\n".encode()
        + side_media + b"\\r\\n"
        + b"--" + side_boundary.encode() + b"--"
    )
    side_response = requests.post(
        "https://www.googleapis.com/upload/drive/v3/files?uploadType=multipart&supportsAllDrives=true&fields=id,name,webViewLink",
        data=side_body,
        headers={
            "Authorization": f"Bearer {user_access_token}",
            "Content-Type": f"multipart/related; boundary={side_boundary}",
        },
        timeout=180,
    )
    if not side_response.ok:
        raise RuntimeError(
            f"Google Drive upload failed for {drive_name}: "
            f"HTTP {side_response.status_code}: {side_response.text[:600]}"
        )
    return side_response.json()


sidecar_uploads = {}
for local_name, suffix, mime_type in [
    ("subtitles.srt", "_subtitles.srt", "text/plain"),
    ("subtitles.ass", "_subtitles.ass", "text/plain"),
    ("word_timestamps.json", "_word_timestamps.json", "application/json"),
    ("alignment_report.json", "_alignment_report.json", "application/json"),
]:
    saved_sidecar = upload_sidecar(local_name, f"{episode_id}{suffix}", mime_type)
    sidecar_uploads[local_name] = {
        "drive_file_id": saved_sidecar.get("id"),
        "drive_file_name": saved_sidecar.get("name"),
        "drive_web_view_link": saved_sidecar.get("webViewLink"),
    }

print(json.dumps({
    "status": "rendered_and_uploaded",
    "episode_id": episode_id,
    "output": str(output),
    "drive_file_id": uploaded.get("id"),
    "drive_file_name": uploaded.get("name"),
    "drive_web_view_link": uploaded.get("webViewLink"),
    "sidecar_files": sidecar_uploads,
    "subtitle_alignment": alignment_report,
}))
