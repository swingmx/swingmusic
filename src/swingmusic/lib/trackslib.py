"""
This library contains all the functions related to tracks.
"""

import io
import os
import pathlib
import subprocess
from concurrent.futures import ThreadPoolExecutor

from swingmusic.lib.pydub.pydub import AudioSegment
from swingmusic.lib.pydub.pydub.silence import detect_leading_silence
from swingmusic.lib.pydub.pydub.utils import db_to_float, mediainfo_json

# Seconds of audio inspected at either end of a track.
SILENCE_WINDOW = 30


def decode_tail(filepath: pathlib.Path) -> AudioSegment:
    """
    Decodes the last SILENCE_WINDOW seconds of a file.
    """
    # -sseof before -i seeks to the tail instead of decoding the file from its start
    wav = subprocess.run(
        [AudioSegment.converter, "-v", "error", "-sseof", f"-{SILENCE_WINDOW}", "-i", str(filepath), "-vn", "-f", "wav", "-"],
        capture_output=True,
        check=True,
    ).stdout
    return AudioSegment.from_file(io.BytesIO(wav), format="wav")


def trailing_silence(audio: AudioSegment, min_len=1000, thresh=-40.0, step=10) -> int:
    """
    Milliseconds of silence at the end of `audio`: the length of the last range pydub's
    detect_silence(audio, min_len, thresh, step) returns when that range reaches the end, else 0.

    Walks back from the end and stops once the silence has ended, instead of testing every window.
    """
    last = len(audio) - min_len
    if last < 0:
        return 0

    limit = db_to_float(thresh) * audio.max_possible_amplitude

    def silent(i: int) -> bool:
        return audio[i : i + min_len].rms <= limit

    if not silent(last):
        return 0

    start = last
    i = (last - 1) // step * step
    # detect_silence joins silent windows that start within min_len of each other
    while i >= 0 and start - i <= min_len:
        if silent(i):
            start = i
        i -= step

    return len(audio) - start


def get_leading_silence_end(filepath: pathlib.Path):
    """
    Returns the leading silence of a track.
    """
    format = filepath.suffix.replace(".", "")
    try:
        # only the start is inspected, so only the start is decoded
        audio = AudioSegment.from_file(filepath, format=format, duration=SILENCE_WINDOW)
        silence = detect_leading_silence(audio, silence_threshold=-40.0, chunk_size=10)
    except Exception as e:
        return 0

    return silence if silence > 1000 else 0


def get_trailing_silence_start(filepath: str):
    """
    Returns the trailing silence of a track.
    """
    try:
        duration = round(float(mediainfo_json(str(filepath))["format"]["duration"]) * 1000)
        audio = decode_tail(filepath)
    except Exception as e:
        return None

    return duration - trailing_silence(audio)


def get_silence_paddings(ending_file: str, starting_file: str):
    """
    Returns the ending silence of a track and the starting silence of the next.
    """
    starting_file = pathlib.Path(starting_file)
    ending_file = pathlib.Path(ending_file)


    silence = {"starting_file": 0, "ending_file": 0}

    # Threads, not processes: the decoding already runs in ffmpeg, and a process costs more to start than the work itself.
    with ThreadPoolExecutor(max_workers=2) as pool:
        ending = pool.submit(get_trailing_silence_start, ending_file) if ending_file.exists() else None
        starting = pool.submit(get_leading_silence_end, starting_file) if starting_file.exists() else None

        if ending:
            silence["ending_file"] = ending.result()

        if starting:
            silence["starting_file"] = starting.result()

    return silence
