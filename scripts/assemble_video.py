import json
import os
import subprocess
import uuid
from pathlib import Path

from google.oauth2 import service_account
from google.auth.transport.requests import AuthorizedSession

manifest = json.loads(os.environ["ASSETS_MANIFEST"])
episode_id = manifest["episode_id"]
assets = manifest["files"]
work = Path("work")
work.mkdir(exist_ok=True)

required = ["narration.wav", "subtitles.srt"] + [f"{episode_id}_{i}.png" for i in range(1, 16)]
missing = [name for name in required if name not in assets]
if missing:
    raise RuntimeError(f"Missing Drive file IDs in manifest: {missing}")

service_account_info = json.loads(os.environ["GOOGLE_SERVICE_ACCOUNT_JSON"])
credentials = service_account.Credentials.from_service_account_info(
    service_account_info,
    scopes=["https://www.googleapis.com/auth/drive"],
)
session = AuthorizedSession(credentials)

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

concat = work / "images.txt"
with concat.open("w", encoding="utf-8") as fp:
    for i in range(1, 16):
        fp.write(f"file '{(work / f'scene_{i:02d}.png').resolve().as_posix()}'\nduration 4\n")
    fp.write(f"file '{(work / 'scene_15.png').resolve().as_posix()}'\n")

output = work / f"{episode_id}_final.mp4"
cmd = [
    "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat),
    "-i", str(work / "narration.wav"),
    "-vf", "scale=1080:1920:force_original_aspect_ratio=decrease,"
           "pad=1080:1920:(ow-iw)/2:(oh-ih)/2,setsar=1,"
           "subtitles=work/subtitles.srt:force_style='FontName=DejaVu Sans,FontSize=20,Outline=2,Shadow=1,Alignment=2,MarginV=90'",
    "-r", "30", "-t", "60", "-c:v", "libx264", "-preset", "veryfast",
    "-crf", "23", "-pix_fmt", "yuv420p", "-af", "apad",
    "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(output)
]
subprocess.run(cmd, check=True)

folder_id = os.environ["OUTPUT_DRIVE_FOLDER_ID"]
boundary = "chatgpt_" + uuid.uuid4().hex
metadata = json.dumps({
    "name": f"{episode_id}_final.mp4",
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
upload = session.post(
    "https://www.googleapis.com/upload/drive/v3/files?uploadType=multipart&supportsAllDrives=true&fields=id,name,mimeType,webViewLink",
    data=body,
    headers={"Content-Type": f"multipart/related; boundary={boundary}"},
    timeout=600,
)
upload.raise_for_status()
uploaded = upload.json()
print(json.dumps({
    "status": "rendered_and_uploaded",
    "episode_id": episode_id,
    "output": str(output),
    "drive_file_id": uploaded.get("id"),
    "drive_file_name": uploaded.get("name"),
    "drive_web_view_link": uploaded.get("webViewLink"),
}))
