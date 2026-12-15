import json
import os
import subprocess
import requests
import uuid
from pathlib import Path


manifest = json.loads(os.environ["ASSETS_MANIFEST"])
episode_id = manifest["episode_id"]
assets = manifest["files"]
work = Path("work")
work.mkdir(exist_ok=True)

required = ["narration.wav", "subtitles.srt"] + [f"{episode_id}_{i}.png" for i in range(1, 16)]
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

for i in range(1, 16):
    download_drive_file(assets[f"{episode_id}_{i}.png"], work / f"scene_{i:02d}.png")
download_drive_file(assets["narration.wav"], work / "narration.wav")
download_drive_file(assets["subtitles.srt"], work / "subtitles.srt")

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
    total_cs = max(len(words), round((end - start) * 100))
    base, remainder = divmod(total_cs, len(words))
    karaoke_lines = []
    word_index = 0
    for line in caption_lines:
        line_tokens = []
        for word in line.split():
            duration = base + (1 if word_index < remainder else 0)
            safe_word = word.replace("{", r"\{").replace("}", r"\}")
            line_tokens.append(f"{{\\kf{duration}}}{safe_word}")
            word_index += 1
        karaoke_lines.append(" ".join(line_tokens))
    ass_events.append(
        f"Dialogue: 0,{ass_time(start)},{ass_time(end)},Default,,0,0,0,,"
        + r"\N".join(karaoke_lines)
    )

ass_header = """[Script Info]
Title: Story subtitles
ScriptType: v4.00+
WrapStyle: 2
ScaledBorderAndShadow: yes
PlayResX: 1080
PlayResY: 1920

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,DejaVu Sans,42,&H0000D7FF,&H00FFFFFF,&H00101010,&H80000000,-1,0,0,0,100,100,0,0,1,3,1,2,110,110,260,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
(work / "subtitles.ass").write_text(ass_header + "\n".join(ass_events) + "\n", encoding="utf-8")


concat = work / "images.txt"
with concat.open("w", encoding="utf-8") as fp:
    for i in range(1, 16):
        fp.write(f"file '{(work / f'scene_{i:02d}.png').resolve().as_posix()}'\nduration 4\n")
    fp.write(f"file '{(work / 'scene_15.png').resolve().as_posix()}'\n")

output = work / f"{episode_id}_final_revised.mp4"
cmd = [
    "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat),
    "-i", str(work / "narration.wav"),
    "-vf", "scale=1080:1920:force_original_aspect_ratio=increase,"
           "crop=1080:1920,setsar=1,"
           "zoompan=z='min(zoom+0.0005,1.06)':d=120:s=1080x1920:fps=30,"
           "subtitles=work/subtitles.ass",
    "-r", "30", "-t", "60", "-c:v", "libx264", "-preset", "veryfast",
    "-crf", "23", "-pix_fmt", "yuv420p", "-af", "atempo=1.08,apad,atrim=duration=60",
    "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(output)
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
