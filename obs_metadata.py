import argparse
import hashlib
import json
import os
import subprocess
from fractions import Fraction
from pathlib import Path

import psycopg
from dotenv import load_dotenv


load_dotenv()
DATABASE_URL = os.getenv("DATABASE_URL")

if not DATABASE_URL:
    raise RuntimeError("DATABASE_URL is not set. Check your .env file.")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()

    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)

    return h.hexdigest()


def parse_fps(value: str | None) -> float | None:
    if not value:
        return None

    try:
        return float(Fraction(value))
    except Exception:
        return None


def probe_video(path: Path) -> dict:
    if not path.exists():
        raise FileNotFoundError(f"Video file not found: {path}")

    try:
        result = subprocess.run(
            [
                "ffprobe",
                "-v", "quiet",
                "-print_format", "json",
                "-show_format",
                "-show_streams",
                str(path),
            ],
            capture_output=True,
            text=True,
            check=True,
        )
    except FileNotFoundError:
        raise RuntimeError(
            "ffprobe was not found. Install FFmpeg and make sure ffprobe is on PATH."
        )

    return json.loads(result.stdout)


def insert_obs_recording(session_id: int, video_path: str) -> int:
    path = Path(video_path)
    meta = probe_video(path)

    fmt = meta.get("format", {})
    streams = meta.get("streams", [])

    video_stream = next((s for s in streams if s.get("codec_type") == "video"), {})
    audio_stream = next((s for s in streams if s.get("codec_type") == "audio"), {})

    duration = float(fmt["duration"]) if fmt.get("duration") else None
    fps = parse_fps(video_stream.get("r_frame_rate"))

    with psycopg.connect(DATABASE_URL) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO exp_obs_recording (
                    session_id, file_path, file_name, file_size_bytes, sha256,
                    duration_sec, video_width, video_height, fps,
                    video_codec, audio_codec, container_format
                )
                VALUES (
                    %(session_id)s, %(file_path)s, %(file_name)s, %(file_size_bytes)s, %(sha256)s,
                    %(duration_sec)s, %(video_width)s, %(video_height)s, %(fps)s,
                    %(video_codec)s, %(audio_codec)s, %(container_format)s
                )
                RETURNING obs_recording_id;
                """,
                {
                    "session_id": session_id,
                    "file_path": str(path.resolve()),
                    "file_name": path.name,
                    "file_size_bytes": path.stat().st_size,
                    "sha256": sha256_file(path),
                    "duration_sec": duration,
                    "video_width": video_stream.get("width"),
                    "video_height": video_stream.get("height"),
                    "fps": fps,
                    "video_codec": video_stream.get("codec_name"),
                    "audio_codec": audio_stream.get("codec_name"),
                    "container_format": fmt.get("format_name"),
                },
            )

            obs_recording_id = cur.fetchone()[0]

        conn.commit()

    print(f"Inserted OBS recording: {obs_recording_id}")
    return obs_recording_id


def main():
    parser = argparse.ArgumentParser(description="Insert OBS recording metadata into PostgreSQL")
    parser.add_argument("--session-id", type=int, required=True)
    parser.add_argument("--video", required=True)

    args = parser.parse_args()

    insert_obs_recording(
        session_id=args.session_id,
        video_path=args.video,
    )


if __name__ == "__main__":
    main()