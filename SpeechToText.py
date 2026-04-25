import queue
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import sounddevice as sd
import whisper
from scipy.io.wavfile import write


FS = 44100
CHANNELS = 1
CHUNK_SECONDS = 10
BLOCK_SECONDS = 0.5
DEVICE_INDEX = 1
WHISPER_MODEL = "base"
CHUNK_SLOTS = 3
CHUNK_DIR = Path("chunks")
RAW_FILE = Path("raw.txt")
NOTES_FILE = Path("notes.txt")
AUTO_RUN_SUMMARIZER = True


@dataclass(frozen=True)
class ChunkJob:
    slot_id: int
    path: Path


audio_frame_queue: "queue.Queue[np.ndarray]" = queue.Queue()
chunk_queue: "queue.Queue[ChunkJob]" = queue.Queue(maxsize=CHUNK_SLOTS)
available_slots: "queue.Queue[int]" = queue.Queue(maxsize=CHUNK_SLOTS)
write_lock = threading.Lock()
stop_event = threading.Event()


def log(message: str) -> None:
    timestamp = time.strftime("%H:%M:%S")
    print(f"[{timestamp}] {message}", flush=True)


def prepare_chunk_directory() -> None:
    CHUNK_DIR.mkdir(exist_ok=True)
    for path in CHUNK_DIR.glob("chunk_*.wav"):
        safe_delete(path)


def ensure_raw_file() -> None:
    RAW_FILE.touch(exist_ok=True)


def prompt_yes_no(message: str) -> bool:
    while True:
        answer = input(f"{message} (yes/no): ").strip().lower()
        if answer in {"yes", "y"}:
            return True
        if answer in {"no", "n"}:
            return False
        print("Please type yes or no.", flush=True)


def confirm_and_clear_output_files() -> bool:
    clear_raw = prompt_yes_no("Clear raw.txt?")
    clear_notes = prompt_yes_no("Clear notes.txt?")

    if not (clear_raw and clear_notes):
        log("Startup cancelled because both files were not approved for clearing.")
        return False

    RAW_FILE.write_text("", encoding="utf-8")
    NOTES_FILE.write_text("", encoding="utf-8")
    log("Cleared raw.txt and notes.txt")
    return True


def safe_delete(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except PermissionError:
        time.sleep(0.1)
        try:
            path.unlink(missing_ok=True)
        except Exception as exc:
            log(f"Delete skipped for {path}: {exc}")
    except Exception as exc:
        log(f"Delete skipped for {path}: {exc}")


def append_text(path: Path, text: str) -> None:
    with write_lock:
        with path.open("a", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()


def queue_chunk(audio_data: np.ndarray, is_final: bool = False) -> None:
    slot_id = available_slots.get()
    chunk_path = CHUNK_DIR / f"chunk_{slot_id}.wav"
    write(chunk_path, FS, audio_data)
    chunk_queue.put(ChunkJob(slot_id=slot_id, path=chunk_path))

    if is_final:
        log(f"Queued final partial chunk {chunk_path.name} for processing")
    else:
        log(f"Queued {chunk_path.name} for processing")


def audio_callback(indata, frames, callback_time, status) -> None:
    del frames, callback_time
    if status:
        log(f"Audio status: {status}")
    audio_frame_queue.put(indata.copy())


def record_audio() -> None:
    chunk_frames_target = int(CHUNK_SECONDS * FS)
    blocksize = int(BLOCK_SECONDS * FS)
    buffered_frames = []
    buffered_count = 0

    log("Recorder thread started")
    try:
        with sd.InputStream(
            samplerate=FS,
            channels=CHANNELS,
            device=DEVICE_INDEX,
            blocksize=blocksize,
            dtype="float32",
            callback=audio_callback,
        ):
            log("Listening to system audio stream")
            while not stop_event.is_set():
                try:
                    frame_block = audio_frame_queue.get(timeout=0.5)
                except queue.Empty:
                    continue

                buffered_frames.append(frame_block)
                buffered_count += len(frame_block)

                while buffered_count >= chunk_frames_target:
                    chunk_audio = np.concatenate(buffered_frames, axis=0)
                    chunk_to_write = chunk_audio[:chunk_frames_target]
                    remainder = chunk_audio[chunk_frames_target:]

                    queue_chunk(chunk_to_write)

                    if len(remainder) > 0:
                        buffered_frames = [remainder]
                        buffered_count = len(remainder)
                    else:
                        buffered_frames = []
                        buffered_count = 0
    except Exception as exc:
        log(f"Recorder thread failed: {exc}")
        stop_event.set()
    finally:
        while True:
            try:
                frame_block = audio_frame_queue.get_nowait()
                buffered_frames.append(frame_block)
                buffered_count += len(frame_block)
            except queue.Empty:
                break

        if buffered_count > 0:
            final_chunk = np.concatenate(buffered_frames, axis=0)
            queue_chunk(final_chunk, is_final=True)

        chunk_queue.put(None)
        log("Recorder thread stopped")


def transcribe_audio(model) -> None:
    log("Transcriber thread started")
    while True:
        job = chunk_queue.get()
        if job is None:
            chunk_queue.task_done()
            break

        log(f"Processing {job.path.name}")

        try:
            if not job.path.exists():
                log(f"Chunk missing before processing: {job.path}")
                continue

            result = model.transcribe(str(job.path), fp16=False)
            text = result.get("text", "").strip()

            if not text:
                log(f"No speech detected in {job.path.name}")
                continue

            append_text(RAW_FILE, text + "\n\n")
        except Exception as exc:
            log(f"Processing failed for {job.path.name}: {exc}")
        finally:
            safe_delete(job.path)
            available_slots.put(job.slot_id)
            chunk_queue.task_done()

    log("Transcriber thread stopped")


def main() -> None:
    if not confirm_and_clear_output_files():
        return

    log("Loading Whisper model...")
    model = whisper.load_model(WHISPER_MODEL)

    prepare_chunk_directory()
    ensure_raw_file()
    for slot_id in range(CHUNK_SLOTS):
        available_slots.put(slot_id)

    log("Speech-to-text capture started")

    recorder = threading.Thread(target=record_audio)
    transcriber = threading.Thread(target=transcribe_audio, args=(model,))
    recorder.start()
    transcriber.start()

    try:
        while recorder.is_alive() and transcriber.is_alive():
            time.sleep(1)
    except KeyboardInterrupt:
        stop_event.set()
        log("Stopping capture...")
    finally:
        recorder.join()
        transcriber.join()
        log("Speech-to-text capture stopped")

    if AUTO_RUN_SUMMARIZER:
        log("Starting summarizer...")
        summarizer_path = Path(__file__).with_name("summarizer.py")
        result = subprocess.run([sys.executable, str(summarizer_path)], check=False)
        if result.returncode != 0:
            log(f"Summarizer exited with code {result.returncode}")


if __name__ == "__main__":
    main()
