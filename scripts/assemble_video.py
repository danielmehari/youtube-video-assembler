import json
import os
import subprocess
import requests
import uuid
import math
import wave
import struct
from pathlib import Path


manifest = json.loads(os.environ["ASSETS_MANIFEST"])
episode_id = manifest["episode_id"]
assets = manifest["files"]
scene_count = int(manifest.get("scene_count", 15))
if scene_count < 1 or scene_count > 15:
    raise RuntimeError(f"scene_count must be between 1 and 15; got {scene_count}")
work = Path("work")
work.mkdir(exist_ok=True)

required = ["story.json"] + [f"{episode_id}_{i}.png" for i in range(1, scene_count + 1)] + [f"scene_{i}.wav" for i in range(1, scene_count + 1)]
missing = [name for name in required if name not in assets]
if missing:
    raise RuntimeError(f"Missing Drive file IDs in manifest: {missing}")

# Authenticate as the user's Google account for both downloads and upload.
oauth_client_id = os.environ["GOOGLE_CLIENT_ID"]
oauth_client_secret = os.environ["GOOGLE_CLIENT_SECRET"]
oauth_refresh_token = os.environ["GOOGLE_REFRESH_TOKEN"]

token_response = requests.post(
    "https://oauth2.googleapis.com/token",
    data={
        "client_id": oauth_client_id,
        "client_secret": oauth_client_secret,
        "refresh_token": oauth_refresh_token,
        "grant_type": "refresh_token",
    },
    timeout=60,
)
if not token_response.ok:
    raise RuntimeError(
        f"Google OAuth token refresh failed: HTTP {token_response.status_code}: "
        f"{token_response.text}"
    )
user_access_token = token_response.json()["access_token"]
session = requests.Session()
session.headers.update({"Authorization": f"Bearer {user_access_token}"})

def download_drive_file(file_id, destination):
    url = f"https://www.googleapis.com/drive/v3/files/{file_id}?alt=media&supportsAllDrives=true"
    response = session.get(url, timeout=180)
    if response.status_code == 404:
        raise RuntimeError(
            f"Google Drive returned 404 for file ID {file_id}. "
            "Check that the service account has access to this file or its parent folder. "
            "If the file is in a Shared Drive, supportsAllDrives is enabled in this request."
        )
    response.raise_for_status()
    Path(destination).write_bytes(response.content)

for i in range(1, scene_count + 1):
    download_drive_file(assets[f"{episode_id}_{i}.png"], work / f"scene_{i:02d}.png")
    download_drive_file(assets[f"scene_{i}.wav"], work / f"scene_{i:02d}.wav")
download_drive_file(assets["story.json"], work / "story.json")

story = json.loads((work / "story.json").read_text(encoding="utf-8"))
scenes = story.get("scenes", [])
if len(scenes) < scene_count:
    raise RuntimeError(f"Expected at least {scene_count} story scenes; received {len(scenes)}")
scenes = scenes[:scene_count]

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

scene_durations = []
for i, scene in enumerate(scenes, start=1):
    if not str(scene.get("narration_line", "")).strip():
        raise RuntimeError(f"Scene {i} has no narration_line")
    scene_durations.append(probe_duration(work / f"scene_{i:02d}.wav"))

total_duration = sum(scene_durations)
if total_duration < 10 or total_duration > 120:
    raise RuntimeError(f"Unexpected total narration duration: {total_duration:.2f}s")

# Normalize every narration segment to the same PCM format before joining.
# Tiny edge fades prevent clicks/static-like bursts at scene boundaries without
# changing the segment durations or the subtitle timing.
normalized_dir = work / "normalized_voice"
normalized_dir.mkdir(exist_ok=True)
voice_list = work / "voice_segments_normalized.txt"
with voice_list.open("w", encoding="utf-8") as fp:
    for i, duration in enumerate(scene_durations, start=1):
        source = work / f"scene_{i:02d}.wav"
        normalized = normalized_dir / f"scene_{i:02d}.wav"
        edge_fade = min(0.02, duration / 10.0)
        edge_fade_out_start = max(0.0, duration - edge_fade)
        subprocess.run([
            "ffmpeg", "-y", "-i", str(source),
            "-af",
            f"aresample=48000,aformat=sample_fmts=s16:channel_layouts=stereo,"
            f"afade=t=in:st=0:d={edge_fade:.6f},"
            f"afade=t=out:st={edge_fade_out_start:.6f}:d={edge_fade:.6f}",
            "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(normalized)
        ], check=True)
        fp.write(f"file '{normalized.resolve().as_posix()}'\n")
subprocess.run([
    "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(voice_list),
    "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(work / "narration.wav")
], check=True)

# Build subtitle cues from the same narration_line and exact measured scene durations.
def srt_time(seconds):
    ms = round(seconds * 1000)
    hh = ms // 3600000
    mm = (ms // 60000) % 60
    ss = (ms // 1000) % 60
    mmm = ms % 1000
    return f"{hh:02d}:{mm:02d}:{ss:02d},{mmm:03d}"

subtitle_blocks = []
cursor = 0.0
for i, (scene, duration) in enumerate(zip(scenes, scene_durations), start=1):
    caption = str(scene["narration_line"]).strip()
    subtitle_blocks.append(
        f"{i}\n{srt_time(cursor)} --> {srt_time(cursor + duration)}\n{caption}"
    )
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
        fade_out = min(1.0, max(0.0, (duration - t) / 4.0))
        value = (pad + pluck) * fade_in * fade_out
        value = max(-0.95, min(0.95, value))
        samples.extend(struct.pack("<h", int(value * 32767)))
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(sample_rate)
        audio.writeframes(samples)

make_background_music(work / "background_music.wav", manifest.get("category", "general"), duration=total_duration)


# Convert scene-level SRT captions into styled ASS karaoke subtitles.
# Each word is highlighted in sequence, approximating a polished short-form story caption.
import re

def srt_time_to_seconds(value):
    hh, mm, rest = value.split(":")
    ss, ms = rest.split(",")
    return int(hh) * 3600 + int(mm) * 60 + int(ss) + int(ms) / 1000

def ass_time(seconds):
    centiseconds = max(0, round(seconds * 100))
    hh = centiseconds // 360000
    mm = (centiseconds // 6000) % 60
    ss = (centiseconds // 100) % 60
    cc = centiseconds % 100
    return f"{hh}:{mm:02d}:{ss:02d}.{cc:02d}"

srt_text = (work / "subtitles.srt").read_text(encoding="utf-8-sig")
blocks = re.split(r"\n\s*\n", srt_text.strip())
ass_events = []
for block in blocks:
    lines = block.splitlines()
    if len(lines) < 3 or "-->" not in lines[1]:
        continue
    start_text, end_text = [part.strip() for part in lines[1].split("-->")]
    start = srt_time_to_seconds(start_text)
    end = srt_time_to_seconds(end_text)
    caption = " ".join(lines[2:]).replace(r"\N", " ").strip()
    # Break captions into two balanced, readable lines so text never runs off-screen.
    words_for_lines = caption.split()
    wrapped_lines = []
    current_line = ""
    for caption_word in words_for_lines:
        candidate = f"{current_line} {caption_word}".strip()
        if len(candidate) > 30 and current_line:
            wrapped_lines.append(current_line)
            current_line = caption_word
        else:
            current_line = candidate
    if current_line:
        wrapped_lines.append(current_line)
    if len(wrapped_lines) > 2:
        # Use a narrower width for unusually long narration cues.
        wrapped_lines = []
        current_line = ""
        for caption_word in words_for_lines:
            candidate = f"{current_line} {caption_word}".strip()
            if len(candidate) > 25 and current_line:
                wrapped_lines.append(current_line)
                current_line = caption_word
            else:
                current_line = candidate
        if current_line:
            wrapped_lines.append(current_line)
    caption = r"\N".join(wrapped_lines[:3])
    caption_lines = caption.split(r"\N")
    words = [word for line in caption_lines for word in line.split()]
    if not words:
        continue
    # Word Fade: reveal each word with a short opacity fade, keeping earlier words visible.
    cue_duration = max(0.05, end - start)
    word_count = len(words)
    word_slot_ms = max(1, round(cue_duration * 1000 / word_count))
    fade_ms = min(220, max(120, round(word_slot_ms * 0.45)))
    fade_words = []
    word_index = 0
    for line in caption_lines:
        line_tokens = []
        for word in line.split():
            offset_ms = min(max(0, round(word_index * cue_duration * 1000 / word_count)), max(0, round(cue_duration * 1000) - fade_ms))
            safe_word = word.replace("{", r"\\{").replace("}", r"\\}")
            line_tokens.append(f"{{\\\\alpha&HFF&\\\\t({offset_ms},{offset_ms + fade_ms},\\\\alpha&H00&)}}{safe_word}")
            word_index += 1
        fade_words.append(" ".join(line_tokens))
    karaoke_lines = fade_words
    ass_events.append(
        f"Dialogue: 0,{ass_time(start)},{ass_time(end)},Default,,0,0,0,,"
        + r"\N".join(karaoke_lines)
    )

# AB is the bold-weight toggle: enabled = heavy text; disabled = regular text.
subtitle_bold_value = manifest.get("subtitle_bold", True)
if isinstance(subtitle_bold_value, str):
    subtitle_bold = subtitle_bold_value.strip().lower() in ("1", "true", "yes", "on")
else:
    subtitle_bold = bool(subtitle_bold_value)
ass_bold = -1 if subtitle_bold else 0

ass_header = f"""[Script Info]
Title: Story subtitles
ScriptType: v4.00+
WrapStyle: 2
ScaledBorderAndShadow: yes
PlayResX: 1080
PlayResY: 1920

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Inter,38,&H00FFFFFF,&H00FFFFFF,&H00101010,&H80000000,{ass_bold},0,0,0,100,100,0,0,1,1,3,2,110,110,260,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
(work / "subtitles.ass").write_text(ass_header + "\n".join(ass_events) + "\n", encoding="utf-8")


clips_list = work / "clips.txt"
with clips_list.open("w", encoding="utf-8") as fp:
    for i, duration in enumerate(scene_durations, start=1):
        clip = work / f"scene_clip_{i:02d}.mp4"
        video_filter = "scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,setsar=1,zoompan=z='min(zoom+0.0005,1.06)':d=1:s=1080x1920:fps=30"
        clip_cmd = [
            "ffmpeg", "-y", "-loop", "1", "-framerate", "30",
            "-i", str(work / f"scene_{i:02d}.png"),
            "-t", f"{duration:.6f}", "-vf", video_filter,
            "-an", "-c:v", "libx264", "-preset", "veryfast",
            "-crf", "23", "-pix_fmt", "yuv420p", str(clip)
        ]
        subprocess.run(clip_cmd, check=True)
        fp.write(f"file '{clip.resolve().as_posix()}'\n")

fade_duration = min(4.0, total_duration)
fade_start = max(0.0, total_duration - fade_duration)
output = work / f"{episode_id}_final_revised.mp4"
filter_complex = (
    f"[1:a]apad,atrim=duration={total_duration:.6f},"
    f"afade=t=out:st={fade_start:.6f}:d={fade_duration:.6f},volume=1.0[voice];"
    f"[2:a]volume=0.16,afade=t=in:st=0:d={min(2.0,total_duration):.6f},"
    f"afade=t=out:st={fade_start:.6f}:d={fade_duration:.6f}[music];"
    "[voice][music]amix=inputs=2:duration=longest:dropout_transition=2,"
    "alimiter=limit=0.95[aout]"
)
cmd = [
    "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(clips_list),
    "-i", str(work / "narration.wav"),
    "-i", str(work / "background_music.wav"),
    "-filter_complex", filter_complex,
    "-map", "0:v", "-map", "[aout]",
    "-vf", "subtitles=work/subtitles.ass",
    "-r", "30", "-t", f"{total_duration:.6f}", "-c:v", "libx264", "-preset", "veryfast",
    "-crf", "23", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(output)
]
subprocess.run(cmd, check=True)

# Upload using the same user OAuth access token used for downloads.
folder_id = os.environ["OUTPUT_DRIVE_FOLDER_ID"]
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
print(json.dumps({
    "status": "rendered_and_uploaded",
    "episode_id": episode_id,
    "output": str(output),
    "drive_file_id": uploaded.get("id"),
    "drive_file_name": uploaded.get("name"),
    "drive_web_view_link": uploaded.get("webViewLink"),
}))
